import io
import zipfile
from pathlib import Path

from webfetch_mcp import office
from webfetch_mcp.http_fetch import Fetched
from webfetch_mcp.jats import jats_to_markdown
from webfetch_mcp.pipeline import sniff_kind

FIXTURES = Path(__file__).parent / "fixtures"

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _docx() -> bytes:
    """手工拼一个最小的 docx：一个标题、一段文字、一张 2×2 的表。"""
    def para(text: str, style: str = "") -> str:
        props = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        return f"<w:p>{props}<w:r><w:t>{text}</w:t></w:r></w:p>"

    def row(*cells: str) -> str:
        return "<w:tr>" + "".join(f"<w:tc>{para(cell)}</w:tc>" for cell in cells) + "</w:tr>"

    document = f'<w:document xmlns:w="{_W}"><w:body>{para("年度工作通知", "Heading1")}{para("各单位请按时提交材料。")}<w:tbl>{row("项目", "金额")}{row("培训", "1200")}</w:tbl></w:body></w:document>'
    styles = f'<w:styles xmlns:w="{_W}"><w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/></w:style></w:styles>'
    files = {
        "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/><Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/></Types>',
        "_rels/.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/_rels/document.xml.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>',
        "word/document.xml": document,
        "word/styles.xml": styles,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + content)
    return buffer.getvalue()


def _xlsx() -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.title = "收入明细"
    for line in (["月份", "收入", "备注"], ["1月", 1234.5, "含|竖线"], [None, None, None], ["2月", 2000.0, "两行\n文字"]):
        sheet.append(line)
    book.create_sheet("空表")
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _pptx() -> bytes:
    from pptx import Presentation

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "项目进展"
    slide.placeholders[1].text = "第一点\n第二点"
    slide.notes_slide.notes_text_frame.text = "演讲者备注"
    buffer = io.BytesIO()
    deck.save(buffer)
    return buffer.getvalue()


def test_docx_keeps_heading_and_table():
    body = _docx()
    assert office.sniff(body, "application/msword", "/download") == "docx"  # 服务器声明错了，以文件头为准
    result = office.extract_office(body, "docx")
    assert result.markdown.startswith("# 年度工作通知")
    assert result.title == "年度工作通知"
    assert "各单位请按时提交材料。" in result.markdown
    assert "| 项目 | 金额 |" in result.markdown and "| 培训 | 1200 |" in result.markdown


def test_xlsx_sheets_become_tables():
    body = _xlsx()
    assert office.sniff(body, "application/octet-stream", "/file") == "xlsx"
    result = office.extract_office(body, "xlsx")
    assert "## 收入明细" in result.markdown
    assert "| 月份 | 收入 | 备注 |" in result.markdown
    assert "| 1月 | 1234.5 | 含\\|竖线 |" in result.markdown
    assert "| 2月 | 2000 | 两行<br>文字 |" in result.markdown
    assert "空表" not in result.markdown  # 没有内容的工作表不输出


def test_pptx_slides():
    body = _pptx()
    assert office.sniff(body, "", "/slides.pptx") == "pptx"
    result = office.extract_office(body, "pptx")
    assert "## 第 1 张：项目进展" in result.markdown
    assert "- 第一点" in result.markdown and "- 第二点" in result.markdown
    assert "备注：演讲者备注" in result.markdown


def test_legacy_doc_text_is_extracted():
    body = (FIXTURES / "sample.doc").read_bytes()
    assert office.sniff(body, "application/octet-stream", "/attachment") == "doc"
    result = office.extract_office(body, "doc")
    assert "关于开展二〇二六年度检查工作的通知" in result.markdown
    assert "本次检查覆盖全部在册单位，共 128 家。English words mixed in" in result.markdown
    assert "1 | 第一中学 | 3,200.50" in result.markdown
    assert "HYPERLINK" not in result.markdown  # 域代码不出现在正文里
    assert result.notes


def test_other_archives_are_not_office_documents():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("readme.txt", "hello")
    assert office.sniff(buffer.getvalue(), "application/zip", "/a.zip") is None
    assert office.sniff(b"%PDF-1.7", "application/pdf", "/a.pdf") is None
    assert office.extract_office(b"PK\x03\x04broken", "docx").markdown == ""  # 损坏的文件不抛异常


def test_pipeline_recognises_office_documents():
    fetched = Fetched(requested_url="https://e.cn/f", final_url="https://e.cn/f", status=200, headers={"content-type": "application/octet-stream"}, body=_xlsx())
    assert sniff_kind(fetched) == "office"


def test_rows_to_markdown_single_column_is_plain_text():
    assert office.rows_to_markdown([["第一段"], [""], ["第二段"]]) == "第一段\n\n第二段"
    assert office.rows_to_markdown([[""], [""]]) == ""


JATS = """<?xml version="1.0"?>
<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta><title-group><article-title>T</article-title></title-group></article-meta></front>
<body>
<sec><title>Introduction</title><p>Gene editing is powerful.<xref ref-type="bibr"><sup>1</sup></xref><sup>,</sup><xref ref-type="bibr"><sup>2</sup></xref> See <ext-link xlink:href="https://example.org/data">the data</ext-link> and H<sub>2</sub>O.</p>
<sec><title>Background</title><p>Details with <italic>emphasis</italic>.</p>
<table-wrap><label>Table 1</label><caption><title>Comparison</title><p>of tools</p></caption><table><thead><tr><th>Tool</th><th>Cost</th></tr></thead><tbody><tr><td>ZFN</td><td>high</td></tr></tbody></table></table-wrap>
<fig><label>Figure 1</label><caption><p>Timeline of development.</p></caption><graphic xlink:href="f1.jpg"/></fig>
</sec></sec>
<sec><title>Supplementary</title><supplementary-material><media xlink:href="s1.pdf"/></supplementary-material></sec>
</body>
<back><ack><p>We thank everyone.</p></ack>
<ref-list><title>References</title>
<ref id="r1"><label>1.</label><mixed-citation>Li H., Yang Y. Genome editing. <source>Nature</source>. 2020;5:1. PMID: 123.<pub-id pub-id-type="pmid">123</pub-id></mixed-citation></ref>
<ref id="r2"><element-citation><person-group><name><surname>Urnov</surname><given-names>FD</given-names></name></person-group><article-title>Zinc finger nucleases</article-title><source>Nat Rev Genet</source><year>2010</year><volume>11</volume><fpage>636</fpage><lpage>646</lpage></element-citation></ref>
</ref-list></back></article>"""


def test_jats_to_markdown():
    text = jats_to_markdown(JATS)
    assert text.startswith("## Introduction")
    assert "### Background" in text  # 小节比所属章节低一级
    assert "powerful.[1,2] See [the data](https://example.org/data)" in text  # 相邻的引用上标合并
    assert "**Table 1.** Comparison of tools" in text
    assert "| Tool | Cost |" in text and "| ZFN | high |" in text
    assert "**Figure 1.** Timeline of development." in text
    assert "Supplementary" not in text  # 内容被移走后只剩标题的小节不保留
    assert "## Acknowledgments\n\nWe thank everyone." in text
    assert "1. Li H., Yang Y. Genome editing. Nature. 2020;5:1. PMID: 123." in text
    assert "2. Urnov FD. Zinc finger nucleases. Nat Rev Genet. 2010. 11:636–646" in text


def test_jats_without_body_gives_nothing():
    assert jats_to_markdown("<article><front/></article>") == ""
    assert jats_to_markdown("not xml at all") == ""


def test_legacy_xls_sheets_become_tables():
    body = (FIXTURES / "sample.xls").read_bytes()
    assert office.sniff(body, "application/octet-stream", "/download") == "xls"
    result = office.extract_office(body, "xls")
    assert "## 招聘岗位表" in result.markdown
    assert "| 序号 | 岗位 | 人数 | 截止日期 |" in result.markdown
    assert "| 1 | 教师 | 3 | 2026-12-31 |" in result.markdown
    assert "| 2 | 会计\\|出纳 | 1.5 | 2027-01-15 |" in result.markdown
    assert "空表" not in result.markdown


def test_jats_tables_collected_at_end_of_article_are_kept():
    xml = """<article><body><sec><title>Results</title><p>See Table 1.</p></sec></body><back/>
    <floats-group><table-wrap><label>Table 1</label><caption><p>Trials.</p></caption>
    <table><thead><tr><th>Study</th><th>Design</th></tr></thead><tbody><tr><td>PREDIMED</td><td>RCT</td></tr></tbody></table></table-wrap>
    <fig><label>Figure 1</label><caption><p>Overview.</p></caption></fig></floats-group></article>"""
    text = jats_to_markdown(xml)
    assert "## Figures and Tables" in text
    assert "**Table 1.** Trials." in text and "| PREDIMED | RCT |" in text
    assert "**Figure 1.** Overview." in text
