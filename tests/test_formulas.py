import datetime as dt

import pytest

from webfetch_mcp import extract
from webfetch_mcp.formulas import loose_date, tidy_tex


def _math(tex: str, *, display: str = "inline", shown: str = "乱") -> str:
    """LaTeXML 风格的公式：MathML 的可见文字（shown）后面跟着 TeX 源码注解。"""
    escaped = tex.replace("&", "&amp;").replace("<", "&lt;")
    return (
        f'<math alttext="{escaped}" class="ltx_Math" display="{display}"><semantics><mi>{shown}</mi>'
        f'<annotation encoding="application/x-tex">{escaped}</annotation></semantics></math>'
    )


BIAS = r"\eta=\frac{p_{z}}{p_{x}+p_{y}}"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (r"{\displaystyle E=mc^{2}}", "E=mc^{2}"),
        (r"\displaystyle=\mathrm{Concat}(a)", r"=\mathrm{Concat}(a)"),
        (r"{a}^{b}", "{a}^{b}"),  # 花括号没有包住整个式子
        (r"{\displaystyle a}+{b}", r"{\displaystyle a}+{b}"),
        ("a\n   +  b", "a + b"),
        (r"18.34\pm$0.08\text{\,}\mathrm{\%}$", r"18.34\pm 0.08\text{\,}\mathrm{\%}"),  # 夹在中间的 $ 会弄乱定界符
        (r"\$100", r"\$100"),
        ("\\cos\\theta \\ ", r"\cos\theta"),  # 结尾的反斜杠会把结束定界符转义掉
        (r"a \\", r"a \\"),
        (r"K\left(\vbox{\pgfpicture\makeatletter\lxSVG@x{1}\endpgfpicture}\right)", r"K\left(\vbox{\text{[picture omitted]}}\right)"),
    ],
)
def test_tidy_tex(raw, expected):
    assert tidy_tex(raw) == expected


def test_inline_math_becomes_tex_source():
    bias, less = _math(BIAS), _math("a<b")
    html = f"<p>The bias {bias} matters when {less}.</p>"
    assert extract.html_to_markdown(html) == "The bias $" + BIAS + "$ matters when $a<b$."


def test_math_without_tex_source_keeps_its_text_once():
    html = '<p>Sum <math><semantics><mrow><mi>a</mi><mo>+</mo><mi>b</mi></mrow><annotation-xml encoding="MathML-Content"><ci>a</ci><ci>b</ci></annotation-xml></semantics></math> here.</p>'
    assert extract.html_to_markdown(html) == "Sum a+b here."


def test_katex_shell_is_replaced_as_a_whole():
    inline = (
        '<span class="katex"><span class="katex-mathml"><math><semantics><mrow><mi>x</mi></mrow>'
        '<annotation encoding="application/x-tex">x^2</annotation></semantics></math></span>'
        '<span class="katex-html" aria-hidden="true"><span class="mord">x</span><span class="msupsub">2</span></span></span>'
    )
    block = '<span class="katex-display">' + inline.replace("x^2", "y=x^2") + "</span>"
    text = extract.html_to_markdown(f"<p>Let {inline} be given.</p>{block}<p>Done.</p>")
    assert text == "Let $x^2$ be given.\n\n$$y=x^2$$\n\nDone."


def test_wikipedia_formulas_in_both_page_formats():
    legacy = (
        '<span class="mwe-math-element"><span class="mwe-math-mathml-inline mwe-math-mathml-a11y" style="display: none;">'
        '<math alttext="{\\displaystyle E=mc^{2}}"><semantics><mi>E</mi><annotation encoding="application/x-tex">{\\displaystyle E=mc^{2}}</annotation></semantics></math></span>'
        '<img src="https://wikimedia.org/api/rest_v1/media/math/render/svg/abc" class="mwe-math-fallback-image-inline" alt="{\\displaystyle E=mc^{2}}"></span>'
    )
    assert extract.html_to_markdown(f"<p>Hence {legacy}.</p>") == "Hence $E=mc^{2}$."
    native = (
        '<math class="mwe-math-element mwe-math-element-block" display="block" '
        "data-mw='{\"name\":\"math\",\"body\":{\"extsrc\":\"e^{i x} = \\\\cos x + i \\\\sin x, \"}}'><mrow><mi>e</mi><mi>i</mi><mi>x</mi></mrow></math>"
    )
    assert extract.html_to_markdown(f"<p>one has {native} where</p>") == "one has\n\n$$e^{i x} = \\cos x + i \\sin x,$$\n\nwhere"


def test_bars_inside_table_cells_do_not_split_columns():
    norm, absolute = _math(r"\|x\|"), _math("|a|")
    text = extract.html_to_markdown(f"<table><tr><th>Norm</th><th>Value</th></tr><tr><td>{norm}</td><td>{absolute}</td></tr></table>")
    assert r"| $\Vert x\Vert $ | $\vert a\vert $ |" in text


EQUATION = (
    '<table class="ltx_equation ltx_eqn_table" id="S3.E1"><tbody><tr class="ltx_equation ltx_eqn_row ltx_align_baseline">'
    '<td class="ltx_eqn_cell ltx_eqn_center_padleft"></td>'
    '<td class="ltx_eqn_cell ltx_align_center">' + _math(BIAS + ".", display="block") + "</td>"
    '<td class="ltx_eqn_cell ltx_eqn_center_padright"></td>'
    '<td rowspan="1" class="ltx_eqn_cell ltx_eqn_eqno ltx_align_middle ltx_align_right"><span class="ltx_tag ltx_tag_equation ltx_align_right">(1)</span></td>'
    "</tr></tbody></table>"
)
ALIGNED = (
    '<table class="ltx_equationgroup ltx_eqn_align ltx_eqn_table" id="S3.EGx1">'
    '<tbody id="S3.Ex1"><tr class="ltx_equation ltx_eqn_row ltx_align_baseline"><td class="ltx_eqn_cell ltx_eqn_center_padleft"></td>'
    '<td class="ltx_td ltx_align_right ltx_eqn_cell">' + _math(r"\displaystyle\mathrm{MultiHead}(Q,K,V)") + "</td>"
    '<td class="ltx_td ltx_align_left ltx_eqn_cell">' + _math(r"\displaystyle=\mathrm{Concat}(h_{1},...,h_{n})W^{O}") + "</td>"
    '<td class="ltx_eqn_cell ltx_eqn_center_padright"></td></tr></tbody>'
    '<tbody><tr class="ltx_eqn_row"><td class="ltx_eqn_cell ltx_align_left" colspan="4">and likewise</td></tr></tbody>'
    '<tbody id="S3.Ex2"><tr class="ltx_equation ltx_eqn_row ltx_align_baseline"><td class="ltx_eqn_cell ltx_eqn_center_padleft"></td>'
    '<td class="ltx_td ltx_align_right ltx_eqn_cell">' + _math(r"\displaystyle h_{i}") + "</td>"
    '<td class="ltx_td ltx_align_left ltx_eqn_cell">' + _math(r"\displaystyle=A(QW_{i})") + "</td>"
    '<td class="ltx_eqn_cell ltx_eqn_center_padright"></td>'
    '<td class="ltx_eqn_cell ltx_eqn_eqno"><span class="ltx_tag ltx_tag_equation">(2a)</span></td></tr></tbody></table>'
)


def test_latexml_display_equations_leave_their_layout_tables():
    text = extract.html_to_markdown(f'<div class="ltx_para"><p class="ltx_p">parameterized by</p>{EQUATION}<p class="ltx_p">The bias</p>{ALIGNED}</div>')
    assert text == "\n\n".join(
        [
            "parameterized by",
            "$$" + BIAS + r". \tag{1}$$",
            "The bias",
            r"$$\mathrm{MultiHead}(Q,K,V) =\mathrm{Concat}(h_{1},...,h_{n})W^{O}$$",
            "and likewise",
            r"$$h_{i} =A(QW_{i}) \tag{2a}$$",
        ]
    )
    assert "|" not in text


def test_latexml_equation_keeps_its_anchor():
    before, after = "Some text before the equation. " * 30, "More text after it. " * 30
    html = f'<html><body><div class="ltx_page_content"><p class="ltx_p">{before}</p>{EQUATION}<p class="ltx_p">{after}</p></div></body></html>'
    result = extract.extract_html(html, "https://arxiv.org/html/2505.03691", mode="full", anchor="S3.E1")
    assert result.anchor_offset is not None
    assert result.markdown[result.anchor_offset :].startswith("$$" + BIAS)


def test_latexml_footnotes_are_written_out_once():
    variable = _math("q")
    note = (
        '<span class="ltx_note ltx_role_footnote" id="footnote1"><sup class="ltx_note_mark">1</sup><span class="ltx_note_outer">'
        '<span class="ltx_note_content"><sup class="ltx_note_mark">1</sup>\n<span class="ltx_tag ltx_tag_note">1</span>\n     \n'
        f"   To see why, take {variable} and scale it.</span></span></span>"
    )
    mark = (
        '<span class="ltx_note ltx_role_footnotemark" id="footnotex1"><sup class="ltx_note_mark">1</sup><span class="ltx_note_outer">'
        '<span class="ltx_note_content"><sup class="ltx_note_mark">1</sup><span class="ltx_note_type">footnotemark: </span> <span class="ltx_tag ltx_tag_note">1</span> </span></span></span>'
    )
    thanks = (
        '<span class="ltx_note ltx_note_frontmatter ltx_role_thanks" id="id1"><sup class="ltx_note_mark">†</sup><span class="ltx_note_outer">'
        '<span class="ltx_note_content"><sup class="ltx_note_mark">†</sup><span class="ltx_note_type">thanks: </span>Equal contribution.<br class="ltx_break"></span></span></span>'
    )
    text = extract.html_to_markdown(f'<p class="ltx_p">small gradients{note}. Jakob{mark} and Ashish{thanks} agree.</p>')
    assert text == "small gradients^1^ (footnote: To see why, take $q$ and scale it.). Jakob^1^ and Ashish^†^ (thanks: Equal contribution.) agree."


def test_latexml_list_markers_and_listing_lines():
    numbered = (
        '<ol class="ltx_enumerate"><li class="ltx_item" style="list-style-type:none;"><span class="ltx_tag ltx_tag_item">1.</span> <div class="ltx_para"><p class="ltx_p">First step.</p></div></li>'
        '<li class="ltx_item" style="list-style-type:none;"><span class="ltx_tag ltx_tag_item">2.</span> <div class="ltx_para"><p class="ltx_p">Second step.</p></div></li></ol>'
    )
    lettered = '<ol class="ltx_enumerate"><li class="ltx_item"><span class="ltx_tag ltx_tag_item">(a)</span> <div class="ltx_para"><p class="ltx_p">Case one.</p></div></li></ol>'
    bullets = '<ul class="ltx_itemize"><li class="ltx_item" style="list-style-type:none;"><span class="ltx_tag ltx_tag_item">•</span> <div class="ltx_para"><p class="ltx_p">A point.</p></div></li></ul>'
    text = extract.html_to_markdown(numbered + lettered + bullets)
    assert "1. First step." in text and "2. Second step." in text
    assert "1. 1." not in text and "2. 2." not in text
    assert "(a)" in text and "Case one." in text  # 和列表自动生成的编号不一样的标记要留着
    assert "- A point." in text and "•" not in text

    rho = _math(r"\rho")
    listing = (
        '<div class="ltx_listing"><div class="ltx_listingline" id="alg1.l1">\n<span class="ltx_tag ltx_tag_listingline"><span class="ltx_text">1:</span></span>\n'
        f"   Draw {rho}\n uniformly\n</div>"
        '<div class="ltx_listingline" id="alg1.l2">\n<span class="ltx_tag ltx_tag_listingline">2:</span>\n Return it\n</div></div>'
    )
    assert extract.html_to_markdown(listing) == "1: Draw $\\rho$ uniformly\n\n2: Return it"


def _paper(date_line: str, stamp: str) -> str:
    body = "".join(f'<div class="ltx_para"><p class="ltx_p">Paragraph {index} of the paper body with enough words to count as the main text.</p></div>' for index in range(30))
    return (
        "<html><head><title>A Paper</title></head><body>"
        f'<div class="ltx_page_main"><div id="watermark-tr">{stamp}</div><div class="ltx_page_content"><article class="ltx_document">'
        f'<h1 class="ltx_title ltx_title_document">A Paper</h1><div class="ltx_dates">{date_line}</div>{body}</article></div></div></body></html>'
    )


def test_latexml_conversion_date_is_dropped_but_a_real_date_stays():
    stamp = "arXiv:2505.03691v1 [quant-ph] 06 May 2025"
    converted_later = extract.extract_html(_paper("August 24, 2026", stamp), "https://arxiv.org/html/2505.03691v1").markdown
    assert "August 24, 2026" not in converted_later and "Paragraph 0" in converted_later
    written_by_authors = extract.extract_html(_paper("(Dated: May 6, 2025)", stamp), "https://arxiv.org/html/2505.03691v1").markdown
    assert "(Dated: May 6, 2025)" in written_by_authors
    no_stamp = extract.extract_html(_paper("August 24, 2026", ""), "https://ar5iv.labs.arxiv.org/html/2505.03691").markdown
    assert "August 24, 2026" in no_stamp  # 没有可比的提交日期时不动


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("arXiv:1706.03762v7 [cs.CL] 02 Aug 2023", dt.date(2023, 8, 2)),
        ("(Dated: August 24, 2026)", dt.date(2026, 8, 24)),
        ("Sept. 3rd, 2024", dt.date(2024, 9, 3)),
        ("2025-05-06", dt.date(2025, 5, 6)),
        ("May 2025", None),
        ("31 Feb 2025", None),
        ("", None),
    ],
)
def test_loose_date(text, expected):
    assert loose_date(text) == expected


def _page(title: str, body: str) -> str:
    return f"<html><head><title>{title}</title></head><body><main>{body}</main></body></html>"


def test_title_is_not_added_twice_when_the_heading_differs_only_in_markup():
    filler = "".join(f"<p>这是正文的第 {index} 段，内容足够长，可以被识别为页面的主要内容，而不是导航或者页脚。</p>" for index in range(12))
    with_code = extract.extract_html(_page("asyncio 的概念概述", f"<h1><code>asyncio</code> 的概念概述</h1>{filler}"), "https://example.com/a").markdown
    assert with_code.count("的概念概述") == 1
    order = _math(r"C^{2,\beta}")
    garbled_title = "An Optimal C2,βC^{2,\\beta} Estimate for the Complex Monge-Ampère Equation"  # <title> 里的公式是乱的
    paper = _page(garbled_title, f"<h1>An Optimal {order} Estimate for the Complex Monge-Ampère Equation</h1>{filler}")
    assert extract.extract_html(paper, "https://example.com/b").markdown.count("Monge-Ampère Equation") == 1


def test_title_is_still_added_when_its_words_only_occur_in_running_text():
    filler = "".join(f"<p>Paragraph {index}: a list of both supported and un-supported functions, sorted into logical groups for reference.</p>" for index in range(12))
    text = extract.extract_html(_page("Supported Functions", filler), "https://example.com/c").markdown
    assert text.startswith("# Supported Functions\n")


def test_links_without_a_target_keep_only_their_text():
    assert extract.html_to_markdown('<p>Email: <a href="mailto:">a@example.com</a>, <a href="mailto:b@example.com">b</a></p>') == "Email: a@example.com, [b](mailto:b@example.com)"
