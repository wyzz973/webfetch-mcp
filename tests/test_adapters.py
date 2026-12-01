import asyncio

import pytest

from webfetch_mcp import adapters
from webfetch_mcp.adapters import Adapters, PaperRef, clean_doi, npm_ref, paper_ref, stackexchange_ref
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
