"""Office 文档 → Markdown：docx、xlsx、pptx，以及旧版二进制的 .doc、.xls。

政务、高校类站点的搜索结果里，附件直链很常见。新格式用成熟的库转换，能保留标题、表格；
旧版 .doc 只做文字提取（按文件里的"文字片段表"把正文读出来），不保留标题层级和表格结构。
"""

from __future__ import annotations

import datetime as dt
import io
import os
import re
import struct
import zipfile

from .extract import Extracted, html_to_markdown, tidy_markdown, visible_len

_ZIP_MAGIC = b"PK\x03\x04"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

_BY_MIME = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.ms-word.document.macroenabled.12": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.ms-excel.sheet.macroenabled.12": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.openxmlformats-officedocument.presentationml.slideshow": "pptx",
    "application/msword": "doc",
    "application/vnd.ms-excel": "xls",
    "application/vnd.ms-powerpoint": "ppt",
}
_BY_EXT = {
    ".docx": "docx", ".docm": "docx", ".xlsx": "xlsx", ".xlsm": "xlsx", ".pptx": "pptx", ".ppsx": "pptx",
    ".doc": "doc", ".wps": "doc", ".xls": "xls", ".ppt": "ppt",
}  # fmt: skip
_ZIP_FORMATS = ("docx", "xlsx", "pptx")
_OLE_FORMATS = ("doc", "xls", "ppt")

LABELS = {"docx": "Word 文档", "doc": "Word 文档（旧版 .doc）", "xlsx": "Excel 表格", "xls": "Excel 表格（旧版 .xls）", "pptx": "PPT 演示文稿", "ppt": "PPT 演示文稿（旧版 .ppt）"}

MAX_ROWS = 3000  # 每个工作表最多转换的行数
MAX_COLS = 40


def sniff(body: bytes, mime: str, path: str) -> str | None:
    """判断响应体是不是 Office 文档，返回 docx / xlsx / pptx / doc / xls / ppt，不是则返回 None。

    以文件头为准：服务器声明的类型经常是错的（.docx 标成 application/msword，或一律 octet-stream）。
    """
    head = body[:8]
    declared = _BY_MIME.get(mime) or _BY_EXT.get(os.path.splitext(path)[1].lower())
    if head.startswith(_ZIP_MAGIC):
        if declared in _ZIP_FORMATS:
            return declared
        try:
            names = set(zipfile.ZipFile(io.BytesIO(body)).namelist())
        except (zipfile.BadZipFile, OSError, ValueError):
            return None
        for marker, fmt in (("word/document.xml", "docx"), ("xl/workbook.xml", "xlsx"), ("ppt/presentation.xml", "pptx")):
            if marker in names:
                return fmt
        return None
    if head == _OLE_MAGIC:
        if declared in _OLE_FORMATS:
            return declared
        try:
            import olefile

            ole = olefile.OleFileIO(io.BytesIO(body))
            try:
                if ole.exists("WordDocument"):
                    return "doc"
                if ole.exists("Workbook") or ole.exists("Book"):
                    return "xls"
                if ole.exists("PowerPoint Document"):
                    return "ppt"
            finally:
                ole.close()
        except Exception:  # noqa: BLE001 —— 不是合法的复合文档就当普通二进制处理
            return None
    return None


def extract_office(body: bytes, fmt: str) -> Extracted:
    try:
        if fmt == "docx":
            return _docx(body)
        if fmt == "xlsx":
            return _xlsx(body)
        if fmt == "pptx":
            return _pptx(body)
        if fmt == "doc":
            return _doc(body)
        if fmt == "xls":
            return _xls(body)
    except Exception as exc:  # noqa: BLE001 —— 损坏或加密的文档可能抛出各种解析异常
        return Extracted(markdown="", extractor=fmt, notes=[f"{LABELS.get(fmt, fmt)}解析失败（{type(exc).__name__}），文件可能已损坏或加了密码"])
    return Extracted(markdown="", extractor=fmt, notes=[f"暂不支持{LABELS.get(fmt, fmt)}"])


def _finish(markdown: str, fmt: str, *, meta: dict[str, str] | None = None, notes: list[str] | None = None) -> Extracted:
    markdown = tidy_markdown(markdown)
    heading = re.search(r"^#{1,3}\s+(.+)$", markdown, re.M)
    return Extracted(
        markdown=markdown,
        title=heading.group(1).strip() if heading and fmt in ("docx", "doc") else None,
        extractor=fmt,
        text_len=visible_len(markdown),
        meta=meta or {},
        notes=notes or [],
    )


# --------------------------------------------------------------------------- 表格


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else f"{value:.10g}"
    if isinstance(value, dt.datetime):
        return value.strftime("%Y-%m-%d") if (value.hour, value.minute, value.second) == (0, 0, 0) else value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    return str(value).strip()


def rows_to_markdown(rows: list[list[str]]) -> str:
    """把二维单元格转成 Markdown 表格；去掉全空的行和末尾全空的列。"""
    rows = [row for row in rows if any(cell for cell in row)]
    if not rows:
        return ""
    width = min(MAX_COLS, max(max((i + 1 for i, cell in enumerate(row) if cell), default=0) for row in rows))
    if width == 0:
        return ""
    if width == 1:
        return "\n\n".join(row[0] for row in rows if row and row[0])  # 只有一列：其实是几段文字，不是表格

    def line(row: list[str]) -> str:
        cells = [(row[i] if i < len(row) else "").replace("|", "\\|").replace("\r", "").replace("\n", "<br>") for i in range(width)]
        return "| " + " | ".join(cells) + " |"

    out = [line(rows[0]), "| " + " | ".join(["---"] * width) + " |"]
    out.extend(line(row) for row in rows[1:])
    return "\n".join(out)


# --------------------------------------------------------------------------- 新格式


def _docx(body: bytes) -> Extracted:
    import mammoth

    # 内嵌图片默认会被转成 base64 塞进结果里，这里不要图片数据
    result = mammoth.convert_to_html(io.BytesIO(body), convert_image=mammoth.images.img_element(lambda image: {"src": ""}))
    return _finish(html_to_markdown(result.value), "docx")


def _xlsx(body: bytes) -> Extracted:
    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(body), read_only=True, data_only=True)
    parts: list[str] = []
    notes: list[str] = []
    try:
        for sheet in book.worksheets:
            if getattr(sheet, "sheet_state", "visible") != "visible":
                continue
            rows: list[list[str]] = []
            blank_run = 0
            for row in sheet.iter_rows(values_only=True):
                cells = [_cell(value) for value in row[: MAX_COLS + 1]]
                if any(cells):
                    blank_run = 0
                    rows.append(cells)
                else:
                    blank_run += 1
                    if blank_run > 200:  # 有些文件把整列一百万行都声明成"已使用"
                        break
                if len(rows) > MAX_ROWS:
                    notes.append(f"工作表“{sheet.title}”行数很多，只转换了前 {MAX_ROWS} 行")
                    rows = rows[:MAX_ROWS]
                    break
            table = rows_to_markdown(rows)
            if table:
                parts.append(f"## {sheet.title}\n\n{table}")
    finally:
        book.close()
    return _finish("\n\n".join(parts), "xlsx", meta={"sheets": str(len(parts))}, notes=notes)


def _pptx(body: bytes) -> Extracted:
    from pptx import Presentation

    deck = Presentation(io.BytesIO(body))
    parts: list[str] = []

    def walk(shapes):
        for shape in shapes:
            if shape.shape_type == 6 and hasattr(shape, "shapes"):  # 组合图形
                yield from walk(shape.shapes)
            else:
                yield shape

    for index, slide in enumerate(deck.slides, 1):
        title_shape = slide.shapes.title
        title = title_shape.text_frame.text.strip() if title_shape is not None and title_shape.has_text_frame else ""
        lines: list[str] = []
        for shape in walk(slide.shapes):
            if title_shape is not None and shape.shape_id == title_shape.shape_id:
                continue
            if getattr(shape, "has_table", False) and shape.has_table:
                table = rows_to_markdown([[cell.text.strip() for cell in row.cells] for row in shape.table.rows])
                if table:
                    lines.append("\n" + table + "\n")
                continue
            if shape.has_text_frame:
                for paragraph in shape.text_frame.paragraphs:
                    text = "".join(run.text for run in paragraph.runs).strip()
                    if text:
                        lines.append("  " * (paragraph.level or 0) + "- " + text)
        if slide.has_notes_slide:
            remark = (slide.notes_slide.notes_text_frame.text or "").strip() if slide.notes_slide.notes_text_frame is not None else ""
            if remark:
                lines.append(f"\n备注：{remark}")
        heading = f"## 第 {index} 张" + (f"：{title}" if title else "")
        parts.append(heading + ("\n\n" + "\n".join(lines) if lines else ""))
    return _finish("\n\n".join(parts), "pptx", meta={"slides": str(len(deck.slides))})


# --------------------------------------------------------------------------- 旧版二进制格式


def _xls(body: bytes) -> Extracted:
    import xlrd

    book = xlrd.open_workbook(file_contents=body, on_demand=True)
    parts: list[str] = []
    notes: list[str] = []
    for sheet in book.sheets():
        if getattr(sheet, "visibility", 0) != 0:
            continue
        limit = min(sheet.nrows, MAX_ROWS)
        if sheet.nrows > MAX_ROWS:
            notes.append(f"工作表“{sheet.name}”共 {sheet.nrows} 行，只转换了前 {MAX_ROWS} 行")
        rows: list[list[str]] = []
        for index in range(limit):
            cells: list[str] = []
            for cell in sheet.row(index)[: MAX_COLS + 1]:
                value: object = cell.value
                if cell.ctype == xlrd.XL_CELL_DATE:
                    try:
                        value = xlrd.xldate_as_datetime(cell.value, book.datemode)
                    except Exception:  # noqa: BLE001
                        value = cell.value
                elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                    value = "TRUE" if cell.value else "FALSE"
                elif cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK, xlrd.XL_CELL_ERROR):
                    value = None
                cells.append(_cell(value))
            rows.append(cells)
        table = rows_to_markdown(rows)
        if table:
            parts.append(f"## {sheet.name}\n\n{table}")
    return _finish("\n\n".join(parts), "xls", meta={"sheets": str(len(parts))}, notes=notes)


_FIELD_CODE = re.compile(r"\x13[^\x13\x14\x15]*\x14")  # 域代码（如 HYPERLINK "…"）：只留域的显示结果
_FIELD_EMPTY = re.compile(r"\x13[^\x13\x14\x15]*\x15")  # 没有显示结果的域
_CONTROL = re.compile(r"[\x00-\x08\x0e-\x1f]")


def _doc(body: bytes) -> Extracted:
    import olefile

    ole = olefile.OleFileIO(io.BytesIO(body))
    try:
        if not ole.exists("WordDocument"):
            return Extracted(markdown="", extractor="doc", notes=["文件不是 Word 文档"])
        word = ole.openstream("WordDocument").read()
        flags = struct.unpack_from("<H", word, 0x0A)[0]
        if flags & 0x0100:
            return Extracted(markdown="", extractor="doc", notes=["Word 文档已加密，无法提取文字"])
        table_name = "1Table" if flags & 0x0200 else "0Table"
        if not ole.exists(table_name):
            return Extracted(markdown="", extractor="doc", notes=["Word 文档结构不完整（可能是 Word 6/95 之前的格式），无法提取文字"])
        table = ole.openstream(table_name).read()
    finally:
        ole.close()
    main_chars = struct.unpack_from("<I", word, 0x4C)[0]  # 正文字符数；之后是脚注、页眉页脚等
    clx_offset, clx_size = struct.unpack_from("<II", word, 0x01A2)
    text = _doc_text(word, table[clx_offset : clx_offset + clx_size])
    if 0 < main_chars < len(text):
        text = text[:main_chars]
    text = _FIELD_CODE.sub("", text)
    text = _FIELD_EMPTY.sub("", text)
    # 表格：单元格以 \x07 结尾，行尾多一个 \x07。这里把同一行的单元格用 " | " 连起来
    text = text.replace("\x07\x07", "\r").replace("\x07", " | ")
    text = text.replace("\x0b", "\n").replace("\x0c", "\r").replace("\x1e", "-").replace("\xa0", " ")
    text = _CONTROL.sub("", text)
    paragraphs = [re.sub(r"[ \t]+", " ", part).strip() for part in text.split("\r")]
    markdown = "\n\n".join(part for part in paragraphs if part)
    result = _finish(markdown, "doc", notes=["旧版 .doc 文件：只提取了正文文字，标题层级和表格结构没有保留"])
    result.title = None
    return result


def _doc_text(word: bytes, clx: bytes) -> str:
    """按"文字片段表"（piece table）把正文从 WordDocument 流里读出来。

    Word 不保证文字在文件里连续存放：片段表依次给出每一段文字的位置和编码
    （单字节的 cp1252，或 UTF-16）。
    """
    pos = 0
    while pos < len(clx) and clx[pos] == 0x01:  # 前面可能有若干段格式修改记录，跳过
        pos += 3 + struct.unpack_from("<H", clx, pos + 1)[0]
    if pos >= len(clx) or clx[pos] != 0x02:
        raise ValueError("找不到文字片段表")
    size = struct.unpack_from("<I", clx, pos + 1)[0]
    plc = clx[pos + 5 : pos + 5 + size]
    count = (len(plc) - 4) // 12
    if count <= 0:
        raise ValueError("文字片段表为空")
    bounds = struct.unpack_from(f"<{count + 1}I", plc, 0)
    out: list[str] = []
    for index in range(count):
        position = struct.unpack_from("<I", plc, 4 * (count + 1) + 8 * index + 2)[0]
        chars = bounds[index + 1] - bounds[index]
        if chars <= 0:
            continue
        if position & 0x40000000:  # 单字节编码存放
            start = (position & 0x3FFFFFFF) // 2
            out.append(word[start : start + chars].decode("cp1252", "replace"))
        else:
            start = position & 0x3FFFFFFF
            out.append(word[start : start + 2 * chars].decode("utf-16-le", "replace"))
    return "".join(out)
