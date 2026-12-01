import asyncio

import pytest

from webfetch_mcp import adapters
from webfetch_mcp.adapters import (
    Adapters,
    PaperRef,
    arxiv_abs_ref,
    arxiv_header,
    arxiv_meta,
    clean_doi,
    npm_ref,
    paper_ref,
    stackexchange_ref,
)
from webfetch_mcp.config import Settings
from webfetch_mcp.document import Document


def test_npm_ref():
    assert npm_ref("https://www.npmjs.com/package/corsfix/v/1.0.6?activeTab=code") == ("corsfix", "1.0.6")
    assert npm_ref("https://npmjs.com/package/@types/node") == ("@types/node", None)
    assert npm_ref("https://www.npmjs.com/search?q=cors") is None
    assert npm_ref("https://example.com/package/corsfix") is None


def test_stackexchange_ref():
    assert stackexchange_ref("https://stackoverflow.com/questions/11227809/why-is-it-faster") == ("stackoverflow.com", "question", 11227809)
    assert stackexchange_ref("https://math.stackexchange.com/q/12345") == ("math.stackexchange.com", "question", 12345)
    assert stackexchange_ref("https://ja.stackoverflow.com/a/777/1") == ("ja.stackoverflow.com", "answer", 777)
    assert stackexchange_ref("https://stackoverflow.com/questions/tagged/python") is None
    assert stackexchange_ref("https://stackoverflow.blog/2024/01/01/post") is None
    assert stackexchange_ref("https://chat.stackoverflow.com/questions/1") is None


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://journals.aps.org/pra/abstract/10.1103/zr6v-vpkv", PaperRef(doi="10.1103/zr6v-vpkv")),
        ("https://dl.acm.org/doi/full/10.1145/3604281", PaperRef(doi="10.1145/3604281")),
        ("https://www.tandfonline.com/doi/full/10.1080/19490976.2024.2426610?scroll=top&needAccess=true", PaperRef(doi="10.1080/19490976.2024.2426610")),
        ("https://iopscience.iop.org/article/10.1088/2631-8695/aec0fe/meta", PaperRef(doi="10.1088/2631-8695/aec0fe")),
        ("https://www.biorxiv.org/content/10.1101/2024.01.01.573855v2.full", PaperRef(doi="10.1101/2024.01.01.573855")),
        ("https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0123456", PaperRef(doi="10.1371/journal.pone.0123456")),
        ("https://www.nature.com/articles/s41586-021-03819-2", PaperRef(doi="10.1038/s41586-021-03819-2")),
        ("https://arxiv.org/abs/2505.03691v2", PaperRef(doi="10.48550/arxiv.2505.03691")),
        ("https://papers.ssrn.com/sol3/papers.cfm?abstract_id=3082972", PaperRef(doi="10.2139/ssrn.3082972")),
        ("https://www.sciencedirect.com/science/article/pii/S2352304226004563", PaperRef(pii="S2352304226004563")),
        ("https://www.cell.com/cell/fulltext/S0092-8674(24)00123-4", PaperRef(pii="S0092867424001234")),
        ("https://europepmc.org/article/MED/42739036", PaperRef(epmc=("MED", "42739036"))),
        ("https://pmc.ncbi.nlm.nih.gov/articles/PMC11567240/", PaperRef(epmc=("PMC", "PMC11567240"))),
        ("https://pubmed.ncbi.nlm.nih.gov/39535126/", PaperRef(epmc=("MED", "39535126"))),
        (
            "https://academic.oup.com/eurheartj/article/46/8/719/7921410",
            PaperRef(locate="doi_starts_with:10.1093/,biblio.volume:46,biblio.issue:8,biblio.first_page:719", journal="eurheartj"),
        ),
        (
            "https://pubs.aip.org/aip/jcp/article/165/20/201101/3409211/Quantum-flow-algorithm",
            PaperRef(
                locate="doi_starts_with:10.1063/,biblio.volume:165,biblio.issue:20,biblio.first_page:201101",
                journal="jcp",
                words=("quantum", "flow", "algorithm"),
            ),
        ),
        (
            "https://www.mdpi.com/2072-6643/18/17/2864",
            PaperRef(locate="primary_location.source.issn:2072-6643,biblio.volume:18,biblio.issue:17,biblio.first_page:2864"),
        ),
    ],
)
def test_paper_ref(url, expected):
    assert paper_ref(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/blog/how-to-fix-cors",
        "https://www.zhihu.com/question/19550225",
        "https://ieeexplore.ieee.org/document/11256766",
        "https://academic.oup.com/journals/pages/about_us",
        "https://www.mdpi.com/journal/nutrients",
    ],
)
def test_ordinary_pages_are_not_papers(url):
    assert paper_ref(url) is None


def test_clean_doi():
    assert clean_doi("10.1002/ADMA.202300000/full") == "10.1002/adma.202300000"
    assert clean_doi("10.1126/science.adg7879.") == "10.1126/science.adg7879"
    assert clean_doi("10.1007/s11263-020-01316-z.pdf") == "10.1007/s11263-020-01316-z"


OPENALEX_WORK = {
    "id": "https://openalex.org/W1",
    "doi": "https://doi.org/10.1103/ZR6V-VPKV",
    "title": "Sequential decoding",
    "publication_date": "2025-11-20",
    "authorships": [{"author": {"display_name": "A. Author"}}, {"author": {"display_name": "B. Author"}}],
    "primary_location": {"source": {"display_name": "Physical Review A"}},
    "abstract_inverted_index": {"Quantum": [0], "error": [1, 4], "correction": [2], "suppresses": [3]},
    "ids": {"pmid": "https://pubmed.ncbi.nlm.nih.gov/123", "pmcid": "https://www.ncbi.nlm.nih.gov/pmc/articles/12590234"},
    "open_access": {"is_oa": True, "oa_status": "hybrid"},
    "locations": [
        {"landing_page_url": "https://doi.org/10.1103/zr6v-vpkv", "pdf_url": None, "is_oa": True, "source": {"display_name": "Physical Review A"}},
        {"landing_page_url": "https://arxiv.org/abs/2505.03691v3", "pdf_url": "https://arxiv.org/pdf/2505.03691", "is_oa": True, "source": {"display_name": "arXiv"}},
        {"landing_page_url": "https://closed.example.org/x", "pdf_url": None, "is_oa": False, "source": None},
    ],
}


def test_paper_from_openalex():
    paper = adapters.paper_from_openalex(OPENALEX_WORK)
    assert paper.title == "Sequential decoding"
    assert paper.authors == ["A. Author", "B. Author"]
    assert paper.venue == "Physical Review A"
    assert paper.doi == "10.1103/zr6v-vpkv"
    assert paper.abstract == "Quantum error correction suppresses error"
    assert (paper.pmid, paper.pmcid, paper.arxiv) == ("123", "PMC12590234", "2505.03691")
    assert [link for _, link in paper.links] == ["https://doi.org/10.1103/zr6v-vpkv", "https://arxiv.org/pdf/2505.03691"]


def test_crossref_fills_missing_abstract():
    paper = adapters.Paper(title="T", doi="10.1/x")
    adapters.merge_crossref(paper, {"abstract": "<jats:title>Abstract</jats:title><jats:p>Some <jats:italic>findings</jats:italic> here.</jats:p>", "author": [{"given": "Ann", "family": "Lee"}], "issued": {"date-parts": [[2024, 3, 9]]}})
    assert paper.abstract == "Some findings here."
    assert paper.authors == ["Ann Lee"]
    assert paper.date == "2024-03-09"
    assert "Crossref" in paper.sources


def test_paper_from_epmc_and_markdown():
    paper = adapters.paper_from_epmc({
        "title": "Gut microbiome and diet.", "authorString": "Joo JH, Lee S.", "journalInfo": {"journal": {"title": "Nutrients"}},
        "firstPublicationDate": "2026-09-02", "doi": "10.3390/NU18172864", "pmid": "42739036", "pmcid": "PMC13567659",
        "abstractText": "<h4>Background</h4>Diet matters.", "isOpenAccess": "Y",
    })  # fmt: skip
    assert paper.authors == ["Joo JH", "Lee S"]
    assert paper.pmcid == "PMC13567659"
    assert "Diet matters." in paper.abstract
    text = adapters.paper_markdown(paper, "## Introduction\n\nBody text.", "Europe PMC")
    assert text.startswith("# Gut microbiome and diet")
    assert "- DOI：https://doi.org/10.3390/nu18172864" in text
    assert "## 摘要" in text
    assert text.index("以下全文取自：Europe PMC") < text.index("## Introduction")


def test_npm_markdown():
    packument = {
        "name": "corsfix", "description": "CORS proxy client", "dist-tags": {"latest": "2.1.0"}, "license": "MIT",
        "time": {"created": "2025-01-01T00:00:00Z", "1.0.6": "2025-10-11T08:00:00Z", "2.1.0": "2026-09-20T08:00:00Z"},
        "versions": {
            "1.0.6": {"name": "corsfix", "version": "1.0.6", "dependencies": {"undici": "^6.0.0"}, "repository": {"url": "git+https://github.com/a/b.git"}},
            "2.1.0": {"name": "corsfix", "version": "2.1.0"},
        },
        "readme": "# corsfix\n\nUsage: `fetch(url)`",
    }  # fmt: skip
    text, notes = adapters.npm_markdown(packument, "1.0.6")
    assert "- 最新版本：2.1.0（2026-09-20 发布）" in text
    assert "- 本页指定的版本：1.0.6（2025-10-11 发布）" in text
    assert "`undici` ^6.0.0" in text
    assert "- 代码仓库：https://github.com/a/b" in text
    assert "npm install corsfix@1.0.6" in text
    assert "Usage: `fetch(url)`" in text
    assert notes == []
    _, notes = adapters.npm_markdown(packument, "9.9.9")
    assert "没有版本 9.9.9" in notes[0]


def test_stackexchange_markdown_puts_accepted_answer_first():
    question = {"title": "Why is it &quot;faster&quot;?", "score": 10, "view_count": 1234, "answer_count": 2, "tags": ["c++"], "creation_date": 1340805096,
                "owner": {"display_name": "asker"}, "link": "https://stackoverflow.com/q/1", "body": "<p>Look:</p><pre><code>int x = 1;</code></pre>"}  # fmt: skip
    answers = [
        {"score": 50, "is_accepted": False, "owner": {"display_name": "second"}, "body": "<h2>Big heading</h2><p>Other view.</p>"},
        {"score": 7, "is_accepted": True, "owner": {"display_name": "first"}, "body": "<p>Branch prediction.</p>"},
    ]
    text = adapters.stackexchange_markdown(question, answers)
    assert text.startswith('# Why is it "faster"?')
    assert "浏览 1,234 次" in text
    assert "```\nint x = 1;\n```" in text
    assert text.index("## 回答 1 · 得分 7 · 已采纳 · first") < text.index("## 回答 2 · 得分 50 · second")
    assert "## Big heading" not in text and "**Big heading**" in text


def _blocked(url: str) -> Document:
    return Document(requested_url=url, final_url=url, status=403, via="browser", kind="html", state="blocked", reason="Cloudflare 人机质询")


def test_blocked_paper_page_falls_back_to_open_data(monkeypatch):
    fetched_pages: list[str] = []

    async def fetch_page(url: str, mode: str, render: str) -> Document:
        fetched_pages.append(url)
        return Document(requested_url=url, final_url=url, status=200, via="http", kind="html", state="ok", markdown="# Paper\n\n" + "full text " * 600, text_len=4800)

    adapter = Adapters(Settings(), http=None, fetch_page=fetch_page)  # type: ignore[arg-type]

    async def fake_json(url: str):
        assert "openalex.org/works/doi:10.1103/zr6v-vpkv" in url
        return OPENALEX_WORK | {"ids": {}}

    monkeypatch.setattr(adapter, "_json", fake_json)
    url = "https://journals.aps.org/pra/abstract/10.1103/zr6v-vpkv"
    document = asyncio.run(adapter.fallback(url, _blocked(url), mode="main", render="auto"))
    assert document is not None and document.state == "ok" and document.via == "api"
    assert document.extractor == "paper-full" and document.partial == ""
    assert fetched_pages == ["https://arxiv.org/html/2505.03691"]
    assert "Cloudflare 人机质询" in document.status_text
    assert "预印本与正式发表的版本可能有出入" in document.notes
    assert document.complete


def test_paper_without_open_full_text_is_marked_partial(monkeypatch):
    async def fetch_page(url: str, mode: str, render: str) -> Document:
        raise AssertionError("没有开放版本时不应该去抓别的页面")

    adapter = Adapters(Settings(), http=None, fetch_page=fetch_page)  # type: ignore[arg-type]

    async def fake_json(url: str):
        return OPENALEX_WORK | {"ids": {}, "locations": [], "open_access": {"oa_status": "closed"}}

    monkeypatch.setattr(adapter, "_json", fake_json)
    url = "https://www.science.org/doi/10.1126/science.adg7879"
    document = asyncio.run(adapter.fallback(url, _blocked(url), mode="main", render="auto"))
    assert document is not None and document.extractor == "paper-abstract"
    assert "只有题录和摘要" in document.partial
    assert not document.complete


def test_ambiguous_issue_page_lookup_gives_nothing(monkeypatch):
    adapter = Adapters(Settings(), http=None, fetch_page=None)  # type: ignore[arg-type]

    async def fake_json(url: str):
        return {"results": [OPENALEX_WORK, OPENALEX_WORK]}  # 卷期页命中两篇：无法确定是哪一篇

    monkeypatch.setattr(adapter, "_json", fake_json)
    url = "https://academic.oup.com/eurheartj/article/46/8/719/7921410"
    assert asyncio.run(adapter.fallback(url, _blocked(url), mode="main", render="auto")) is None


def test_issue_page_lookup_must_match_journal_and_title():
    work = {"title": "Quantum flow algorithm: Quantum simulations of chemical systems", "primary_location": {"source": {"display_name": "The Journal of Chemical Physics"}}}
    assert adapters.same_paper(work, PaperRef(locate="x", journal="jcp", words=("quantum", "flow", "algorithm")))
    assert adapters.same_paper({"title": "T", "primary_location": {"source": {"display_name": "European Heart Journal"}}}, PaperRef(locate="x", journal="eurheartj"))
    assert adapters.same_paper({"title": "T", "primary_location": {"source": {"display_name": "Cardiovascular Research"}}}, PaperRef(locate="x", journal="cardiovascres"))
    # 卷期页碰巧相同的另一本刊物、另一篇文章：不能当成同一篇
    assert not adapters.same_paper({"title": "T", "primary_location": {"source": {"display_name": "Brain"}}}, PaperRef(locate="x", journal="eurheartj"))
    assert not adapters.same_paper(work, PaperRef(locate="x", journal="jcp", words=("protein", "folding", "kinetics", "review")))


def test_non_paper_pages_have_no_fallback():
    adapter = Adapters(Settings(), http=None, fetch_page=None)  # type: ignore[arg-type]
    url = "https://www.zhihu.com/question/19550225"
    assert asyncio.run(adapter.fallback(url, _blocked(url), mode="main", render="auto")) is None


def test_staggered_prefers_primary_but_does_not_wait_forever():
    order: list[str] = []

    def source(name: str, seconds: float, value):
        async def run():
            order.append(name)
            await asyncio.sleep(seconds)
            return value

        return run

    async def scenario():
        fast = await adapters._staggered(source("a", 0.0, "primary"), source("b", 0.0, "backup"), delay=0.2)
        slow = await adapters._staggered(source("c", 5.0, "primary"), source("d", 0.01, "backup"), delay=0.05)
        failed = await adapters._staggered(source("e", 0.0, None), source("f", 0.0, "backup"), delay=0.2)
        nothing = await adapters._staggered(source("g", 0.0, None), source("h", 0.0, None), delay=0.2)
        return fast, slow, failed, nothing

    assert asyncio.run(scenario()) == ("primary", "backup", "backup", None)
    assert order == ["a", "c", "d", "e", "f", "g", "h"]  # primary 及时给出结果时不去打扰 backup


# --------------------------------------------------------------------------- arXiv 摘要页


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://arxiv.org/abs/2505.03691", "2505.03691"),
        ("https://arxiv.org/abs/2505.03691v2", "2505.03691v2"),
        ("http://www.arxiv.org/abs/1706.03762V5/", "1706.03762v5"),
        ("https://export.arxiv.org/abs/2505.03691?context=quant-ph", "2505.03691"),
        ("https://arxiv.org/abs/hep-th/9711200", "hep-th/9711200"),
        ("https://arxiv.org/abs/math.GT/0309136v1", "math.GT/0309136v1"),
        ("https://doi.org/10.48550/arXiv.1706.03762", "1706.03762"),
        ("https://doi.org/10.48550/arXiv.hep-th/9711200", "hep-th/9711200"),
    ],
)
def test_arxiv_abs_ref(url, expected):
    assert arxiv_abs_ref(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://arxiv.org/pdf/2505.03691",  # 本身就是全文
        "https://arxiv.org/html/2505.03691v1",
        "https://arxiv.org/list/cs.LG/recent",
        "https://arxiv.org/abs/",
        "https://arxiv.org/abs/2505.03691/extra",
        "https://ar5iv.labs.arxiv.org/html/1706.03762",
        "https://www.alphaxiv.org/abs/2505.03691",
        "https://doi.org/10.1103/zr6v-vpkv",
    ],
)
def test_other_arxiv_and_doi_addresses_are_left_alone(url):
    assert arxiv_abs_ref(url) is None


ARXIV_ABS = """<html><head>
<meta name="citation_title" content="Attention Is All You Need" />
<meta name="citation_author" content="Vaswani, Ashish" />
<meta name="citation_arxiv_id" content="1706.03762" />
<meta name="citation_pdf_url" content="https://arxiv.org/pdf/1706.03762" />
</head><body><div id="abs">
<div class="dateline">
  [Submitted on 12 Jun 2017 (<a href="https://arxiv.org/abs/1706.03762v1">v1</a>), revised 6 Dec 2017 (this version, v5), <em>latest version 2 Aug 2023</em> (<a href="https://arxiv.org/abs/1706.03762v7">v7</a>)]</div>
<h1 class="title mathjax"><span class="descriptor">Title:</span>Attention Is All You Need</h1>
<div class="authors"><span class="descriptor">Authors:</span><a href="/search/cs?query=Vaswani">Ashish Vaswani</a>, <a href="/search/cs?query=Shazeer">Noam Shazeer</a></div>
<blockquote class="abstract mathjax"><span class="descriptor">Abstract:</span>The dominant sequence transduction models are based on recurrent networks.</blockquote>
<div class="metatable"><table summary="Additional metadata">
<tr><td class="tablecell label">Comments:</td><td class="tablecell comments mathjax">15 pages, 5 figures</td></tr>
<tr><td class="tablecell label">Subjects:</td><td class="tablecell subjects"><span class="primary-subject">Computation and Language (cs.CL)</span>
 ; Machine Learning (cs.LG)</td></tr>
<tr><td class="tablecell label">Report number:</td><td class="tablecell jref">HUTP-98/A097</td></tr>
<tr><td class="tablecell label">Cite as:</td><td class="tablecell arxivid"><span class="arxivid"><a href="https://arxiv.org/abs/1706.03762">arXiv:1706.03762</a> [cs.CL]</span></td></tr>
<tr><td class="tablecell label">&nbsp;</td><td class="tablecell arxividv">(or <span class="arxivid"><a href="https://arxiv.org/abs/1706.03762v5">arXiv:1706.03762v5</a> [cs.CL]</span> for this version)</td></tr>
<tr><td class="tablecell label">&nbsp;</td><td class="tablecell arxivdoi"><a href="https://doi.org/10.48550/arXiv.1706.03762">https://doi.org/10.48550/arXiv.1706.03762</a><div class="button-and-tooltip">Focus to learn more</div></td></tr>
<tr><td class="tablecell label">Journal reference:</td><td class="tablecell jref">Adv. Neural Inf. Process. Syst. 30 (2017)</td></tr>
<tr><td class="tablecell label"><abbr title="Digital Object Identifier">Related DOI</abbr>:</td><td class="tablecell doi"><a href="https://doi.org/10.1000/xyz">https://doi.org/10.1000/xyz</a><div class="button-and-tooltip">Focus to learn more</div></td></tr>
</table></div>
<div class="submission-history"><h2>Submission history</h2> From: Ashish Vaswani [<a href="/show-email/f53b7360/1706.03762">view email</a>]<br/>
<strong><a href="/abs/1706.03762v1">[v1]</a></strong> Mon, 12 Jun 2017 17:57:34 UTC (1,102 KB)<br/>
<strong>[v5]</strong> Wed, 6 Dec 2017 03:30:32 UTC (1,124 KB)<br/>
<strong><a href="/abs/1706.03762v7">[v7]</a></strong> Wed, 2 Aug 2023 00:41:18 UTC (1,124 KB)<br/></div></div>
<div class="extra-services"><div class="full-text"><a name="other"></a><span class="descriptor">Full-text links:</span><h2>Access Paper:</h2><ul>
<li><a href="/pdf/1706.03762v5" class="abs-button download-pdf">View PDF</a></li>
<li><a href="https://arxiv.org/html/1706.03762v5" class="abs-button" id="latexml-download-link">HTML (experimental)</a></li>
<li><a href="/src/1706.03762v5" class="abs-button download-eprint">TeX Source</a></li></ul>
<div class="abs-license"><a href="http://arxiv.org/licenses/nonexclusive-distrib/1.0/" title="Rights to this article">view license</a></div></div></div>
</body></html>"""
ARXIV_HTML_LINK = '<li><a href="https://arxiv.org/html/1706.03762v5" class="abs-button" id="latexml-download-link">HTML (experimental)</a></li>'


def test_arxiv_meta_reads_the_abstract_page():
    meta = arxiv_meta(ARXIV_ABS)
    assert meta is not None
    assert (meta.ident, meta.title, meta.authors) == ("1706.03762v5", "Attention Is All You Need", ["Ashish Vaswani", "Noam Shazeer"])
    assert meta.dateline == "Submitted on 12 Jun 2017 (v1), revised 6 Dec 2017 (this version, v5), latest version 2 Aug 2023 (v7)"
    assert meta.history == [("v1", "2017-06-12"), ("v5", "2017-12-06"), ("v7", "2023-08-02")]
    assert meta.fields == [
        ("Comments", "15 pages, 5 figures"),
        ("Subjects", "Computation and Language (cs.CL); Machine Learning (cs.LG)"),
        ("Report number", "HUTP-98/A097"),
        ("Journal reference", "Adv. Neural Inf. Process. Syst. 30 (2017)"),
        ("Related DOI", "https://doi.org/10.1000/xyz"),
    ]
    assert (meta.html_url, meta.pdf_url) == ("https://arxiv.org/html/1706.03762v5", "https://arxiv.org/pdf/1706.03762v5")
    assert meta.license == "http://arxiv.org/licenses/nonexclusive-distrib/1.0/"
    header = arxiv_header(meta, "https://arxiv.org/abs/1706.03762v5")
    assert "- 标题：Attention Is All You Need" in header and "- 作者：Ashish Vaswani、Noam Shazeer" in header
    assert "- 编号：arXiv:1706.03762v5" in header and "- 各版本的提交日期：v1 2017-06-12；v5 2017-12-06；v7 2023-08-02" in header
    assert "- 作者备注：15 pages, 5 figures" in header and "- 报告编号：HUTP-98/A097" in header and "- 相关 DOI：https://doi.org/10.1000/xyz" in header
    assert "Focus to learn more" not in header and "Abstract" not in header
    assert arxiv_meta("<html><body><h1>Some other page</h1></body></html>") is None


def _arxiv_adapter(monkeypatch, page: str, pages: dict[str, Document], *, status: int = 200):
    """适配器：摘要页返回 page，其余地址按 pages 给出抓取结果。返回 (适配器, 请求过的接口地址, 抓过的页面地址)。"""
    asked: list[str] = []
    fetched: list[str] = []

    async def fetch_page(url: str, mode: str, render: str) -> Document:
        fetched.append(url)
        assert mode == "main"
        return pages[url]

    adapter = Adapters(Settings(), http=None, fetch_page=fetch_page)  # type: ignore[arg-type]

    async def fake_get(url: str, **_: object):
        asked.append(url)
        return status, page.encode("utf-8"), "utf-8"

    monkeypatch.setattr(adapter, "_get", fake_get)
    return adapter, asked, fetched


def _fulltext(url: str, *, kind: str = "html", words: int = 900) -> Document:
    markdown = "# Attention Is All You Need\n\n" + "full text " * words
    return Document(requested_url=url, final_url=url, status=200, via="http", kind=kind, state="ok", markdown=markdown, text_len=len(markdown) * 8 // 10,
                    extractor="container" if kind == "html" else "pdf", meta={"site": "arxiv.org", "author": "Affiliation Google Brain Email", "pages": "15"})  # fmt: skip


def test_arxiv_abstract_page_is_replaced_by_the_html_full_text(monkeypatch):
    html_url = "https://arxiv.org/html/1706.03762v5"
    adapter, asked, fetched = _arxiv_adapter(monkeypatch, ARXIV_ABS, {html_url: _fulltext(html_url)})
    document = asyncio.run(adapter.first("https://arxiv.org/abs/1706.03762v5", mode="main", render="auto"))
    assert document is not None and document.state == "ok" and document.complete
    assert asked == ["https://arxiv.org/abs/1706.03762v5"] and fetched == [html_url]
    assert (document.final_url, document.kind, document.origin) == (html_url, "html", "arXiv 的 HTML 全文版")
    assert document.title == "Attention Is All You Need"
    assert document.meta == {"pages": "15", "site": "arXiv", "date": "2017-06-12", "author": "Ashish Vaswani、Noam Shazeer"}
    assert document.markdown.startswith("**arXiv 题录**（取自摘要页 https://arxiv.org/abs/1706.03762v5）")
    assert "**以下全文取自 arXiv 的 HTML 全文版：https://arxiv.org/html/1706.03762v5**\n\n# Attention Is All You Need" in document.markdown
    assert "已改读这篇论文的 HTML 全文版" in document.notes[0]
    assert document.notes[1] == "所请求的是 v5，这篇论文的最新版本是 v7"


def test_arxiv_paper_without_html_version_is_read_from_pdf(monkeypatch):
    pdf_url = "https://arxiv.org/pdf/1706.03762v5"
    adapter, _, fetched = _arxiv_adapter(monkeypatch, ARXIV_ABS.replace(ARXIV_HTML_LINK, ""), {pdf_url: _fulltext(pdf_url, kind="pdf")})
    document = asyncio.run(adapter.first("https://doi.org/10.48550/arXiv.1706.03762", mode="main", render="auto"))
    assert document is not None and fetched == [pdf_url]
    assert (document.final_url, document.kind, document.origin) == (pdf_url, "pdf", "arXiv 的 PDF")
    assert "这一版没有 HTML 全文版" in document.notes[0]
    assert len(document.notes) == 1  # 地址里没有指定版本，不提"最新版本是哪个"


def test_arxiv_html_version_that_did_not_load_falls_back_to_pdf(monkeypatch):
    html_url, pdf_url = "https://arxiv.org/html/1706.03762v5", "https://arxiv.org/pdf/1706.03762v5"
    broken = Document(requested_url=html_url, final_url=html_url, status=404, via="http", kind="html", state="not_found", markdown="No HTML", text_len=7)
    adapter, _, fetched = _arxiv_adapter(monkeypatch, ARXIV_ABS, {html_url: broken, pdf_url: _fulltext(pdf_url, kind="pdf")})
    document = asyncio.run(adapter.first("https://arxiv.org/abs/1706.03762v5", mode="main", render="auto"))
    assert document is not None and fetched == [html_url, pdf_url]
    assert document.final_url == pdf_url and "这一版的 HTML 全文版没有读到" in document.notes[0]


def test_arxiv_falls_through_to_the_abstract_page_when_no_full_text_can_be_read(monkeypatch):
    html_url, pdf_url = "https://arxiv.org/html/1706.03762v5", "https://arxiv.org/pdf/1706.03762v5"
    short = _fulltext(html_url, words=20)  # 转换失败的 HTML 版只有一点点内容
    scanned = Document(requested_url=pdf_url, final_url=pdf_url, status=200, via="http", kind="pdf", state="unsupported", reason="PDF 里没有可提取的文字")
    adapter, _, fetched = _arxiv_adapter(monkeypatch, ARXIV_ABS, {html_url: short, pdf_url: scanned})
    assert asyncio.run(adapter.first("https://arxiv.org/abs/1706.03762v5", mode="main", render="auto")) is None
    assert fetched == [html_url, pdf_url]

    adapter, asked, fetched = _arxiv_adapter(monkeypatch, "<html><body>Not found</body></html>", {}, status=404)
    assert asyncio.run(adapter.first("https://arxiv.org/abs/1706.03762v5", mode="main", render="auto")) is None
    assert asked == ["https://arxiv.org/abs/1706.03762v5"] and fetched == []


def test_arxiv_abstract_page_is_fetched_as_is_in_full_mode(monkeypatch):
    adapter, asked, fetched = _arxiv_adapter(monkeypatch, ARXIV_ABS, {})
    assert asyncio.run(adapter.first("https://arxiv.org/abs/1706.03762v5", mode="full", render="auto")) is None
    assert asked == [] and fetched == []
