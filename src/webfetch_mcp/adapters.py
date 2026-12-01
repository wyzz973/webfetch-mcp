"""站点适配：对少数站点，改从它自己的官方接口或开放数据接口读取同一份内容。

有些页面对程序访问一律要求人机验证，但同一份内容本来就有供程序读取的正规渠道。这里只用这类渠道：
站点自己的官方接口（npm registry、Stack Exchange API），以及学术界的开放数据
（OpenAlex、Crossref、Europe PMC，和论文的开放获取版本）。不涉及任何绕过验证的手段。

两种时机：
- 优先：npm 包页、Stack Exchange 问答页。页面必然要过人机验证，接口稳定，直接读接口，
  省掉注定失败的页面请求；接口失败时仍会回到正常抓取流程。
  arXiv 的摘要页也在这一类，原因不同：页面能抓到，但上面只有摘要，全文在同一篇论文的
  HTML 版和 PDF 里，所以改读全文，把摘要页上的题录附在开头。
- 兜底：论文页。先按正常流程抓页面（能抓到时页面上有全文），没成功才按地址里的编号
  （DOI、PII、PMID 等）去开放数据里取题录和摘要，再读它的开放获取全文。
"""

from __future__ import annotations

import asyncio
import datetime as dt
import html as html_lib
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from .config import Settings
from .document import Document, describe_failure
from .extract import html_to_markdown, tidy_markdown, visible_len
from .http_fetch import ACCEPT_HTML, FetchError, HttpFetcher, decode_text
from .jats import jats_to_markdown
from .netguard import BlockedAddressError

log = logging.getLogger("webfetch.adapters")

_WS = re.compile(r"\s+")
_TAG = re.compile(r"<[^>]+>")

PageFetcher = Callable[[str, str, str], Awaitable[Document]]  # (地址, mode, render) → 文档
T = TypeVar("T")


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def _day(timestamp: float | int | None) -> str:
    if not timestamp:
        return ""
    return dt.datetime.fromtimestamp(timestamp, tz=dt.UTC).strftime("%Y-%m-%d")


def _plain(text: object) -> str:
    """去掉内嵌的标记（JATS、MathML、HTML），得到一行纯文字。"""
    if not isinstance(text, str):
        return ""
    return _WS.sub(" ", html_lib.unescape(_TAG.sub(" ", text))).strip()


# --------------------------------------------------------------------------- 识别地址

_NPM_PATH = re.compile(r"^/package/((?:@[^/]+/)?[^/]+)(?:/v/([^/]+))?/?$")


def npm_ref(url: str) -> tuple[str, str | None] | None:
    """npm 包页 → (包名, 版本或 None)。"""
    parts = urlsplit(url)
    if _host(url) != "npmjs.com":
        return None
    match = _NPM_PATH.match(unquote(parts.path))
    return (match.group(1), match.group(2)) if match else None


_SE_DOMAINS = ("stackoverflow.com", "superuser.com", "serverfault.com", "askubuntu.com", "mathoverflow.net", "stackapps.com", "stackexchange.com")
_SE_NOT_QA = {"stackexchange.com", "api.stackexchange.com", "data.stackexchange.com", "chat.stackexchange.com", "chat.stackoverflow.com", "openid.stackexchange.com"}
_SE_PATH = re.compile(r"^/(?:(?:questions|q)/(\d+)|a/(\d+))(?:/|$)")


def stackexchange_ref(url: str) -> tuple[str, str, int] | None:
    """Stack Exchange 问答页 → (站点域名, "question" 或 "answer", 编号)。"""
    host = _host(url)
    if host in _SE_NOT_QA or not any(host == domain or host.endswith("." + domain) for domain in _SE_DOMAINS):
        return None
    match = _SE_PATH.match(urlsplit(url).path)
    if not match:
        return None
    if match.group(1):
        return host, "question", int(match.group(1))
    return host, "answer", int(match.group(2))


# 新式编号 2505.03691，旧式编号 hep-th/9711200、math.GT/0309136
_ARXIV_ID = r"(\d{4}\.\d{4,5}|[a-z][a-z-]*(?:\.[A-Za-z-]+)?/\d{7})"
_ARXIV_ABS = re.compile(rf"^/abs/{_ARXIV_ID}(v\d+)?/?$", re.I)
_ARXIV_DOI = re.compile(rf"^/10\.48550/arxiv\.{_ARXIV_ID}(v\d+)?/?$", re.I)


def arxiv_abs_ref(url: str) -> str | None:
    """arXiv 摘要页的地址（或指向它的 arXiv DOI）→ 论文编号，地址里写了版本就带上（如 2505.03691v2）。

    只认摘要页：/pdf/ 和 /html/ 的地址本身就是全文，照常抓取即可。
    """
    host = _host(url)
    path = unquote(urlsplit(url).path)
    if host in ("arxiv.org", "export.arxiv.org", "browse.arxiv.org"):
        match = _ARXIV_ABS.match(path)
    elif host in ("doi.org", "dx.doi.org"):
        match = _ARXIV_DOI.match(path)
    else:
        return None
    return match.group(1) + (match.group(2) or "").lower() if match else None


@dataclass(frozen=True)
class PaperRef:
    """从论文页地址里认出来的编号，四选一。"""

    doi: str | None = None
    pii: str | None = None  # Elsevier 的文章编号，要先换成 DOI
    epmc: tuple[str, str] | None = None  # Europe PMC 的（来源库, 编号），如 ("MED", "42739036")
    locate: str | None = None  # 地址里没有编号，只有"刊物 + 卷期页"：OpenAlex 的过滤条件
    # 按卷期页反查时用来核对"查到的确实是这一篇"：地址里的刊物简称，和标题里的几个词
    journal: str | None = None
    words: tuple[str, ...] = ()


_DOI = re.compile(r"10\.\d{4,9}/[^\s?#&\"'<>]+")
_DOI_TAIL = re.compile(r"(?:/(?:full|abstract|meta|pdf|epdf|html|fulltext|full-text|figures|references|suppl|pdfplus)|\.(?:pdf|full|abstract|short|long))$", re.I)
_PII = re.compile(r"(?:/pii/|/PII)(S[\dX()\-]{16,22})", re.I)
_PII_PATH = re.compile(r"/(?:fulltext|abstract|pdf|pdfExtended|article)/(S\d{4}-?\d{4}\(\d{2}\)\d{5}-?[\dX])", re.I)
_ELSEVIER_HOSTS = ("sciencedirect.com", "linkinghub.elsevier.com", "cell.com", "thelancet.com")
# 这些出版平台的文章页地址是"刊物/article/卷/期/首页/内部编号"，不含 DOI；右边是该出版方的 DOI 前缀
_BY_ISSUE_PAGE = {
    "academic.oup.com": "10.1093/",
    "diabetesjournals.org": "10.2337/",
    "ashpublications.org": "10.1182/",
    "aacrjournals.org": "10.1158/",
    "direct.mit.edu": "10.1162/",
    "journals.biologists.com": "10.1242/",
    "portlandpress.com": "10.1042/",
    "pubs.aip.org/aip": "10.1063/",
    "pubs.aip.org/asa": "10.1121/",
    "pubs.aip.org/avs": "10.1116/",
    "pubs.aip.org/aapt": "10.1119/",
}
_ISSUE_PAGE_PATH = re.compile(r"^/(?:([\w-]+)/)?([\w-]+)/(?:article|article-abstract|article-pdf|article-split)/(\d+)/([\w.-]+)/([\w.-]+)/\d+(?:/([^/]+))?/?$")
_MDPI_PATH = re.compile(r"^/(\d{4}-\d{3}[\dXx])/(\d+)/(\d+)/(\d+)(?:/|$)")


def clean_doi(raw: str) -> str:
    doi = raw.rstrip(".,;)]}>\"'/")
    for _ in range(3):
        trimmed = _DOI_TAIL.sub("", doi)
        if trimmed == doi:
            break
        doi = trimmed
    if doi.lower().startswith("10.1101/"):  # bioRxiv / medRxiv 的地址在 DOI 后面带版本号
        doi = re.sub(r"v\d+$", "", doi)
    return doi.lower()


def paper_ref(url: str) -> PaperRef | None:
    """认出论文页地址里的编号；不是论文页则返回 None。"""
    parts = urlsplit(url)
    host = _host(url)
    path = unquote(parts.path)
    query = parse_qs(parts.query)

    if host == "europepmc.org":
        match = re.match(r"/(?:article|abstract)/([A-Za-z]{3})/([\w.\-]+)", path)
        if match:
            return PaperRef(epmc=(match.group(1).upper(), match.group(2)))
    if host in ("europepmc.org", "pmc.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov"):
        match = re.search(r"/articles/(PMC\d+)", path, re.I)
        if match:
            return PaperRef(epmc=("PMC", match.group(1).upper()))
    if host == "pubmed.ncbi.nlm.nih.gov":
        match = re.match(r"/(\d+)", path)
        if match:
            return PaperRef(epmc=("MED", match.group(1)))

    if any(host == name or host.endswith("." + name) for name in _ELSEVIER_HOSTS):
        match = _PII.search(path) or _PII_PATH.search(path)
        if match:
            return PaperRef(pii=re.sub(r"[^0-9A-Za-z]", "", match.group(1)).upper())

    # 地址里没有写出 DOI、但能由编号直接得出 DOI 的几个站点
    if host == "nature.com":
        match = re.match(r"/articles/([\w.\-]+)", path)
        if match:
            return PaperRef(doi=f"10.1038/{match.group(1).lower()}")
    if host == "arxiv.org":
        match = re.match(r"/(?:abs|pdf|html)/(\d{4}\.\d{4,5})", path)
        if match:
            return PaperRef(doi=f"10.48550/arxiv.{match.group(1)}")
    if host in ("papers.ssrn.com", "ssrn.com"):
        number = (query.get("abstract_id") or query.get("abstractid") or [""])[0] or (re.search(r"abstract=(\d+)", path + "?" + parts.query) or [None, ""])[1]
        if number.isdigit():
            return PaperRef(doi=f"10.2139/ssrn.{number}")
    if host == "jstor.org":
        match = re.match(r"/stable/(?:pdf/)?(\d+)", path)
        if match:
            return PaperRef(doi=f"10.2307/{match.group(1)}")

    match = _DOI.search(path) or _DOI.search(unquote(parts.query))
    if match:
        return PaperRef(doi=clean_doi(match.group(0)))

    match = _ISSUE_PAGE_PATH.match(path)
    if match:
        section, journal, volume, issue, page, slug = match.groups()
        prefix = _BY_ISSUE_PAGE.get(f"{host}/{section}") if section and f"{host}/{section}" in _BY_ISSUE_PAGE else _BY_ISSUE_PAGE.get(host)
        if prefix:
            words = tuple(word for word in re.split(r"[^a-z0-9]+", (slug or "").lower()) if len(word) > 3)[:8]
            return PaperRef(
                locate=f"doi_starts_with:{prefix},biblio.volume:{volume},biblio.issue:{issue},biblio.first_page:{page}",
                journal=journal.lower(),
                words=words,
            )
    if host == "mdpi.com":
        match = _MDPI_PATH.match(path)
        if match:
            issn, volume, issue, article = match.groups()
            return PaperRef(locate=f"primary_location.source.issn:{issn.upper()},biblio.volume:{volume},biblio.issue:{issue},biblio.first_page:{article}")
    return None


# --------------------------------------------------------------------------- 论文题录


@dataclass
class Paper:
    title: str = ""
    authors: list[str] = field(default_factory=list)
    venue: str = ""
    date: str = ""
    doi: str = ""
    abstract: str = ""
    pmid: str = ""
    pmcid: str = ""
    arxiv: str = ""
    oa_status: str = ""
    links: list[tuple[str, str]] = field(default_factory=list)  # 其他可公开访问的版本：(说明, 地址)
    sources: list[str] = field(default_factory=list)  # 题录取自哪些开放数据


def same_paper(work: dict[str, Any], ref: PaperRef) -> bool:
    """按卷期页反查到的论文，是不是地址指的那一篇。

    一家出版社有几百本刊物，"第 12 卷第 3 期第 201 页"可能不止一篇；目标论文还没被收录时，
    唯一命中的那篇也可能是别的刊物的。所以再核对两样：地址里的刊物简称要能对上刊名
    （简称的字母按顺序出现在刊名里，如 eurheartj → European Heart Journal），
    地址里带标题片段的，片段里的词要有一半出现在标题里。
    """
    if ref.journal:
        name = iter(re.sub(r"[^a-z]", "", _plain((((work.get("primary_location") or {}).get("source")) or {}).get("display_name")).lower()))
        if not all(letter in name for letter in re.sub(r"[^a-z]", "", ref.journal)):
            return False
    if ref.words:
        title = set(re.split(r"[^a-z0-9]+", _plain(work.get("title") or work.get("display_name")).lower()))
        if sum(1 for word in ref.words if word in title) * 2 < len(ref.words):
            return False
    return True


def paper_from_openalex(work: dict[str, Any]) -> Paper:
    paper = Paper(sources=["OpenAlex"])
    paper.title = _plain(work.get("title") or work.get("display_name"))
    paper.authors = [name for name in (_plain(((item or {}).get("author") or {}).get("display_name")) for item in work.get("authorships") or []) if name]
    paper.venue = _plain((((work.get("primary_location") or {}).get("source")) or {}).get("display_name"))
    paper.date = str(work.get("publication_date") or work.get("publication_year") or "")
    paper.doi = str(work.get("doi") or "").removeprefix("https://doi.org/").lower()
    index = work.get("abstract_inverted_index") or {}
    if isinstance(index, dict):
        placed = sorted((position, word) for word, positions in index.items() for position in positions)
        paper.abstract = " ".join(word for _, word in placed)
    ids = work.get("ids") or {}
    match = re.search(r"(\d+)\s*$", str(ids.get("pmid") or ""))
    paper.pmid = match.group(1) if match else ""
    match = re.search(r"(?:PMC)?(\d+)\s*$", str(ids.get("pmcid") or ""), re.I)
    paper.pmcid = f"PMC{match.group(1)}" if match else ""
    access = work.get("open_access") or {}
    paper.oa_status = str(access.get("oa_status") or "")
    seen: set[str] = set()
    for location in work.get("locations") or []:
        location = location or {}
        landing = str(location.get("landing_page_url") or "")
        match = re.search(r"arxiv\.org/abs/([\w.\-/]+?)(?:v\d+)?$", landing)
        if match and not paper.arxiv:
            paper.arxiv = match.group(1)
        if not location.get("is_oa"):
            continue
        link = str(location.get("pdf_url") or landing)
        if not link.startswith("http") or link in seen:
            continue
        seen.add(link)
        label = _plain(((location.get("source")) or {}).get("display_name")) or _host(link)
        paper.links.append((label, link))
    return paper


def merge_crossref(paper: Paper, message: dict[str, Any]) -> None:
    """用 Crossref 的登记信息补上缺的字段（主要是摘要）。"""
    filled = False
    if not paper.title:
        paper.title = _plain((message.get("title") or [""])[0])
        filled = filled or bool(paper.title)
    if not paper.authors:
        for author in message.get("author") or []:
            name = " ".join(part for part in (author.get("given"), author.get("family")) if part) or author.get("name") or ""
            if name:
                paper.authors.append(_plain(name))
        filled = filled or bool(paper.authors)
    if not paper.venue:
        paper.venue = _plain((message.get("container-title") or [""])[0])
    if not paper.date:
        parts = ((message.get("issued") or {}).get("date-parts") or [[]])[0]
        paper.date = "-".join(f"{int(part):02d}" if index else str(part) for index, part in enumerate(parts) if part)
    if not paper.doi:
        paper.doi = str(message.get("DOI") or "").lower()
    if not paper.abstract and message.get("abstract"):
        paper.abstract = re.sub(r"^Abstract\s+", "", _plain(message["abstract"]))
        filled = True
    if filled and "Crossref" not in paper.sources:
        paper.sources.append("Crossref")


def paper_from_epmc(result: dict[str, Any]) -> Paper:
    paper = Paper(sources=["Europe PMC"])
    paper.title = _plain(result.get("title")).rstrip(".")
    paper.authors = [name.strip() for name in str(result.get("authorString") or "").rstrip(".").split(",") if name.strip()]
    paper.venue = _plain((((result.get("journalInfo") or {}).get("journal")) or {}).get("title")) or _plain((result.get("bookOrReportDetails") or {}).get("publisher"))
    paper.date = str(result.get("firstPublicationDate") or result.get("pubYear") or "")
    paper.doi = str(result.get("doi") or "").lower()
    abstract = str(result.get("abstractText") or "")
    paper.abstract = html_to_markdown(abstract) if "<" in abstract else abstract.strip()
    paper.pmid = str(result.get("pmid") or "")
    paper.pmcid = str(result.get("pmcid") or "")
    paper.oa_status = "open" if result.get("isOpenAccess") == "Y" else ""
    for item in ((result.get("fullTextUrlList") or {}).get("fullTextUrl")) or []:
        link = str(item.get("url") or "")
        if link.startswith("http") and str(item.get("availabilityCode") or "") in ("OA", "F") and all(link != known for _, known in paper.links):
            paper.links.append((_plain(item.get("site")) or _host(link), link))
    return paper


_OA_LABEL = {"gold": "是（开放获取期刊）", "diamond": "是（开放获取期刊）", "hybrid": "是（文章本身开放）", "green": "有公开存放的版本", "bronze": "出版方网站可免费阅读", "open": "是", "closed": "否"}


def paper_markdown(paper: Paper, fulltext: str = "", fulltext_source: str = "") -> str:
    lines = [f"# {paper.title or '（未取得标题）'}", ""]
    if paper.authors:
        shown = "、".join(paper.authors[:12])
        lines.append(f"- 作者：{shown}" + (f" 等 {len(paper.authors)} 人" if len(paper.authors) > 12 else ""))
    published = "，".join(part for part in (paper.venue, paper.date) if part)
    if published:
        lines.append(f"- 发表：{published}")
    if paper.doi:
        lines.append(f"- DOI：https://doi.org/{paper.doi}")
    if paper.pmid:
        lines.append(f"- PubMed：https://pubmed.ncbi.nlm.nih.gov/{paper.pmid}/")
    if paper.oa_status:
        lines.append(f"- 开放获取：{_OA_LABEL.get(paper.oa_status, paper.oa_status)}")
    if paper.links:
        lines.append("- 可公开访问的版本：" + "；".join(f"[{label}]({link})" for label, link in paper.links[:4]))
    if paper.abstract:
        lines.extend(["", "## 摘要", "", paper.abstract])
    if fulltext:
        lines.extend(["", "---", "", f"**以下全文取自：{fulltext_source}**", "", fulltext])
    return tidy_markdown("\n".join(lines))


# --------------------------------------------------------------------------- npm、Stack Exchange 的内容整理


def _repository_url(value: object) -> str:
    link = value.get("url") if isinstance(value, dict) else value
    if not isinstance(link, str) or not link:
        return ""
    link = re.sub(r"^git\+", "", link)
    link = re.sub(r"^git://", "https://", link)
    link = re.sub(r"^git@([^:]+):", r"https://\1/", link)
    link = re.sub(r"^github:", "https://github.com/", link)
    return re.sub(r"\.git$", "", link)


def _dependency_line(label: str, table: object) -> str:
    if not isinstance(table, dict) or not table:
        return ""
    return f"- {label}：" + "，".join(f"`{name}` {spec}" for name, spec in list(table.items())[:60]) + ("……" if len(table) > 60 else "")


def npm_markdown(packument: dict[str, Any], wanted: str | None) -> tuple[str, list[str]]:
    """把 registry 返回的包文档整理成 Markdown，返回 (正文, 备注)。完整文档和单个版本的文档都接受。"""
    notes: list[str] = []
    versions = packument.get("versions") if isinstance(packument.get("versions"), dict) else {}
    times = packument.get("time") if isinstance(packument.get("time"), dict) else {}
    latest = (packument.get("dist-tags") or {}).get("latest") or packument.get("version") or ""
    chosen = wanted if wanted and (wanted in versions or not versions) else latest
    if wanted and versions and wanted not in versions:
        notes.append(f"registry 里没有版本 {wanted}，以下是最新版本 {latest} 的信息")
    manifest = versions.get(chosen) or packument
    name = str(packument.get("name") or manifest.get("name") or "")

    def released(version: str) -> str:
        stamp = str(times.get(version) or "")
        return f"（{stamp[:10]} 发布）" if stamp else ""

    lines = [f"# {name}", ""]
    description = _plain(manifest.get("description") or packument.get("description"))
    if description:
        lines.extend([description, ""])
    if manifest.get("deprecated"):
        lines.extend([f"**这个版本已被作者标记为弃用：{_plain(manifest['deprecated'])}**", ""])
    if latest:
        lines.append(f"- 最新版本：{latest}{released(latest)}")
    if wanted and chosen == wanted and wanted != latest:
        lines.append(f"- 本页指定的版本：{wanted}{released(wanted)}")
    license_name = manifest.get("license") or packument.get("license")
    if isinstance(license_name, dict):
        license_name = license_name.get("type")
    if license_name:
        lines.append(f"- 许可证：{license_name}")
    homepage = manifest.get("homepage") or packument.get("homepage")
    if isinstance(homepage, str) and homepage:
        lines.append(f"- 主页：{homepage}")
    repository = _repository_url(manifest.get("repository") or packument.get("repository"))
    if repository:
        lines.append(f"- 代码仓库：{repository}")
    keywords = manifest.get("keywords") or packument.get("keywords")
    if isinstance(keywords, list) and keywords:
        lines.append("- 关键词：" + "，".join(str(word) for word in keywords[:20]))
    maintainers = [str(person.get("name")) for person in packument.get("maintainers") or manifest.get("maintainers") or [] if isinstance(person, dict) and person.get("name")]
    if maintainers:
        lines.append("- 维护者：" + "，".join(maintainers[:10]))
    dist = manifest.get("dist") or {}
    if dist.get("unpackedSize"):
        lines.append(f"- 体积：解包后 {dist['unpackedSize'] / 1024:,.1f} kB" + (f"，{dist['fileCount']} 个文件" if dist.get("fileCount") else ""))
    engines = manifest.get("engines")
    if isinstance(engines, dict) and engines:
        lines.append("- 运行环境要求：" + "，".join(f"{key} {value}" for key, value in engines.items()))
    if name:
        lines.append(f"- 安装：`npm install {name}" + (f"@{chosen}`" if wanted and chosen else "`"))
    dependency_lines = [
        line
        for line in (
            _dependency_line("dependencies", manifest.get("dependencies")),
            _dependency_line("peerDependencies", manifest.get("peerDependencies")),
            _dependency_line("optionalDependencies", manifest.get("optionalDependencies")),
        )
        if line
    ]
    lines.extend(["", f"## 依赖（{chosen}）", ""] + (dependency_lines or ["没有运行时依赖。"]))
    history = sorted(((stamp, version) for version, stamp in times.items() if version in versions and isinstance(stamp, str)), reverse=True)
    if history:
        lines.extend(["", f"## 最近的版本（共 {len(versions)} 个）", ""])
        lines.extend(f"- {version}（{stamp[:10]}）" for stamp, version in history[:12])
    readme = packument.get("readme") or manifest.get("readme") or ""
    if isinstance(readme, str) and readme.strip() and "No README data" not in readme[:60]:
        lines.extend(["", "## README", "", readme.strip()])
    else:
        notes.append("registry 没有返回这个包的 README")
    return tidy_markdown("\n".join(lines)), notes


_HEADING_TAG = re.compile(r"<(/?)h[1-6]\b[^>]*>", re.I)


def _post_markdown(body_html: object, base_url: str) -> str:
    """问题或回答的正文：里面的标题降成加粗，免得和"回答 N"的标题层级混在一起。"""
    if not isinstance(body_html, str):
        return ""
    flattened = _HEADING_TAG.sub(lambda match: "</strong></p>" if match.group(1) else "<p><strong>", body_html)
    return html_to_markdown(flattened, base_url)


def stackexchange_markdown(question: dict[str, Any], answers: list[dict[str, Any]]) -> str:
    link = str(question.get("link") or "")
    title = html_lib.unescape(str(question.get("title") or ""))
    facts = [f"得分 {question.get('score', 0)}"]
    if question.get("view_count") is not None:
        facts.append(f"浏览 {question['view_count']:,} 次")
    facts.append(f"回答 {question.get('answer_count', len(answers))} 个")
    if question.get("creation_date"):
        facts.append(f"提问于 {_day(question['creation_date'])}")
    asker = html_lib.unescape(str((question.get("owner") or {}).get("display_name") or ""))
    if asker:
        facts.append(f"提问者 {asker}")
    lines = [f"# {title}", ""]
    if question.get("tags"):
        lines.append("- 标签：" + "，".join(str(tag) for tag in question["tags"]))
    lines.append("- " + " · ".join(facts))
    if question.get("closed_reason"):
        lines.append(f"- 该问题已关闭：{question['closed_reason']}")
    lines.extend(["", _post_markdown(question.get("body"), link)])
    ordered = sorted(answers, key=lambda item: (not item.get("is_accepted"), -int(item.get("score") or 0)))
    for index, answer in enumerate(ordered, 1):
        tags = [f"得分 {answer.get('score', 0)}"]
        if answer.get("is_accepted"):
            tags.append("已采纳")
        author = html_lib.unescape(str((answer.get("owner") or {}).get("display_name") or ""))
        if author:
            tags.append(author)
        if answer.get("creation_date"):
            tags.append(_day(answer["creation_date"]))
        lines.extend(["", f"## 回答 {index} · " + " · ".join(tags), "", _post_markdown(answer.get("body"), link)])
    return tidy_markdown("\n".join(lines))


# --------------------------------------------------------------------------- arXiv 摘要页的题录


@dataclass
class ArxivMeta:
    """从 arXiv 摘要页读出来的东西：这一版的题录，以及全文在哪。"""

    ident: str = ""  # 带版本号的编号，如 1706.03762v5
    title: str = ""
    authors: list[str] = field(default_factory=list)
    dateline: str = ""  # 页面上的原话，如 Submitted on 12 Jun 2017 (v1), last revised 2 Aug 2023 (this version, v7)
    history: list[tuple[str, str]] = field(default_factory=list)  # 每一版的提交日期：[("v1", "2017-06-12"), ...]
    fields: list[tuple[str, str]] = field(default_factory=list)  # 其余各项：[("Comments", "15 pages, 5 figures"), ...]
    license: str = ""
    html_url: str = ""  # 这一版的 HTML 全文页；页面上没有这个链接就是没有 HTML 版
    pdf_url: str = ""


_ARXIV_VERSION = re.compile(r"\[v(\d+)\]\s*\w{3},\s*(\d{1,2})\s+(\w{3})\s+(\d{4})")
_ARXIV_FIELD_LABELS = {
    "comments": "作者备注",
    "subjects": "学科分类",
    "journal reference": "期刊引用",
    "related doi": "相关 DOI",
    "report number": "报告编号",
    "msc classes": "MSC 分类",
    "acm classes": "ACM 分类",
}


def _node_text(node: object, separator: str = " ") -> str:
    return _WS.sub(" ", node.get_text(separator)).strip() if isinstance(node, Tag) else ""


def arxiv_meta(html: str) -> ArxivMeta | None:
    """解析 arXiv 摘要页。认不出是摘要页时返回 None。"""
    soup = BeautifulSoup(html, "lxml")

    def named(name: str) -> str:
        tag = soup.find("meta", attrs={"name": name})
        return _plain(tag.get("content")) if isinstance(tag, Tag) else ""

    meta = ArxivMeta()
    meta.title = named("citation_title") or re.sub(r"^Title:\s*", "", _node_text(soup.select_one("h1.title")))
    meta.authors = [name for name in (_node_text(link) for link in soup.select(".authors a")) if name]
    versioned = re.search(r"arXiv:(\S+?v\d+)", _node_text(soup.select_one("td.arxividv")))
    meta.ident = versioned.group(1) if versioned else named("citation_arxiv_id")
    if not meta.title or not meta.ident:
        return None
    meta.dateline = _node_text(soup.select_one(".dateline"), "").strip("[] ")
    for number, day, month, year in _ARXIV_VERSION.findall(_node_text(soup.select_one(".submission-history"))):
        try:
            meta.history.append((f"v{number}", dt.datetime.strptime(f"{day} {month} {year}", "%d %b %Y").strftime("%Y-%m-%d")))
        except ValueError:
            continue
    for row in soup.select(".metatable tr"):
        cells = row.find_all("td")
        if len(cells) < 2:
            continue
        kinds = set(cells[1].get("class") or [])
        label = _node_text(cells[0]).rstrip(": ")
        if not label or kinds & {"arxivid", "arxividv", "arxivdoi"}:
            continue  # 编号这几行另外写
        if "doi" in kinds:
            value = "、".join(str(link["href"]) for link in cells[1].find_all("a", href=True) if "doi.org/" in str(link["href"]))
        else:
            value = re.sub(r"\s+;\s*", "; ", _node_text(cells[1]))
        if value:
            meta.fields.append((label, value))
    license_link = soup.select_one(".abs-license a[href]")
    meta.license = str(license_link["href"]) if isinstance(license_link, Tag) else ""
    for link in soup.select(".full-text a[href]"):
        target = urljoin("https://arxiv.org/", str(link["href"]))
        path = urlsplit(target).path
        if _host(target) != "arxiv.org":
            continue
        if path.startswith("/html/") and not meta.html_url:
            meta.html_url = target
        elif path.startswith("/pdf/") and not meta.pdf_url:
            meta.pdf_url = target
    return meta


def arxiv_header(meta: ArxivMeta, abs_url: str) -> str:
    """放在全文前面的题录。摘要不重复写：全文里就有。"""
    lines = [f"**arXiv 题录**（取自摘要页 {abs_url}）", "", f"- 标题：{meta.title}"]
    if meta.authors:
        lines.append("- 作者：" + "、".join(meta.authors[:30]) + (f" 等 {len(meta.authors)} 人" if len(meta.authors) > 30 else ""))
    lines.append(f"- 编号：arXiv:{meta.ident}")
    if meta.dateline:
        lines.append(f"- 提交记录：{meta.dateline}")
    if len(meta.history) > 1:
        lines.append("- 各版本的提交日期：" + "；".join(f"{version} {day}" for version, day in meta.history[:20]))
    for label, value in meta.fields:
        lines.append(f"- {_ARXIV_FIELD_LABELS.get(label.lower(), label)}：{value}")
    if meta.license:
        lines.append(f"- 许可：{meta.license}")
    if meta.pdf_url:
        lines.append(f"- PDF：{meta.pdf_url}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- 编排


class Adapters:
    def __init__(self, settings: Settings, http: HttpFetcher, fetch_page: PageFetcher) -> None:
        self.settings = settings
        self.http = http
        self._fetch_page = fetch_page
        self._se_paused_until = 0.0  # Stack Exchange 接口要求暂停或当日额度用完时，这之前不再调用

    @property
    def enabled(self) -> bool:
        return self.settings.adapters

    # ------------------------------------------------------------------ 取数据

    async def _get(self, url: str, *, accept: str = "application/json", timeout: float = 10.0, attempts: int = 2) -> tuple[int, bytes, str | None]:
        """请求一个接口。这些接口正常时一两秒就返回，所以单次只等 timeout 秒，卡住了就重来一次。"""
        status = 0
        for attempt in range(attempts):
            try:
                fetched = await asyncio.wait_for(self.http.fetch(url, accept=accept), timeout)
            except TimeoutError:
                log.info("接口请求超时 %s", url.split("?", 1)[0])
                continue
            except (FetchError, BlockedAddressError) as exc:
                log.info("接口请求失败 %s：%s", url.split("?", 1)[0], exc)
                return 0, b"", None
            status = fetched.status
            if status == 429 and attempt + 1 < attempts:
                await asyncio.sleep(1.5)  # 公共额度有并发限制，稍等再试一次
                continue
            return status, fetched.body, fetched.header_charset
        return status, b"", None

    async def _json(self, url: str, *, timeout: float = 10.0, attempts: int = 2) -> Any | None:
        status, body, _ = await self._get(url, timeout=timeout, attempts=attempts)
        if status != 200:
            return None
        try:
            return await asyncio.to_thread(json.loads, body)
        except ValueError:
            return None

    def _polite(self, url: str, *, openalex: bool = False) -> str:
        """给学术接口带上运营方自己配置的联系邮箱（它们据此给更稳定的额度）和密钥；没配置就不带。"""
        extra = []
        if self.settings.contact_email:
            extra.append("mailto=" + quote(self.settings.contact_email, safe="@"))
        if openalex and self.settings.openalex_key:
            extra.append("api_key=" + quote(self.settings.openalex_key, safe=""))
        if not extra:
            return url
        return url + ("&" if "?" in url else "?") + "&".join(extra)

    # ------------------------------------------------------------------ 优先走接口的站点

    async def first(self, url: str, *, mode: str = "main", render: str = "auto") -> Document | None:
        """有更合适的地方可读、不必先抓所请求页面的站点。不属于这类站点，或那条路没走通时返回 None。

        npm、Stack Exchange 的页面必然被拦，而官方接口可用，直接读接口。
        arXiv 的摘要页上只有摘要，改读全文；mode 为 full 时调用方要的是页面本身，不改。
        """
        try:
            package = npm_ref(url)
            if package:
                return await self._npm(url, *package)
            question = stackexchange_ref(url)
            if question:
                return await self._stackexchange(url, *question)
            paper = arxiv_abs_ref(url) if mode == "main" else None
            if paper:
                return await self._arxiv(paper, render)
        except Exception:  # noqa: BLE001 —— 适配出错不应影响正常抓取
            log.exception("站点适配出错：%s", url)
        return None

    async def _arxiv(self, ident: str, render: str) -> Document | None:
        """读一篇 arXiv 论文的全文：这一版有 HTML 版就读 HTML 版，没有或没读到就读 PDF，开头附上摘要页的题录。

        摘要页本身没读到、或两种全文都没读到时返回 None，由调用方照常去抓摘要页。
        """
        abs_url = f"https://arxiv.org/abs/{ident}"
        # 摘要页正常一秒内返回；这里读不到就不多等，调用方还会按正常流程（带重试）再抓它一次
        status, body, charset = await self._get(abs_url, accept=ACCEPT_HTML, timeout=10.0, attempts=1)
        if status != 200 or not body:
            return None
        html, _ = decode_text(body, charset)
        meta = await asyncio.to_thread(arxiv_meta, html)
        if meta is None:
            return None
        found: tuple[str, Document] | None = None
        deadline = time.monotonic() + 75  # 两种全文合计最多等这么久
        for name, link in (("HTML 全文版", meta.html_url), ("PDF", meta.pdf_url)):
            remaining = deadline - time.monotonic()
            if not link or remaining < 5:
                continue
            try:
                fetched = await asyncio.wait_for(self._fetch_page(link, "main", render), timeout=min(45.0, remaining))
            except (TimeoutError, FetchError, BlockedAddressError):
                continue
            if fetched.state == "ok" and fetched.kind in ("html", "pdf") and fetched.text_len >= 3000:
                found = (name, fetched)
                break
        if found is None:
            return None
        label, document = found
        note = f"所请求的 arXiv 摘要页上只有摘要，已改读这篇论文的 {label}；开头的题录取自摘要页"
        if label == "PDF":
            note += "（这一版的 HTML 全文版没有读到）" if meta.html_url else "（这一版没有 HTML 全文版）"
        notes = [note]
        asked = re.search(r"v\d+$", ident)
        if asked and meta.history and meta.history[-1][0] != asked.group(0):
            notes.append(f"所请求的是 {asked.group(0)}，这篇论文的最新版本是 {meta.history[-1][0]}")
        source = f"**以下全文取自 arXiv 的 {label}：{document.final_url}**"
        document.markdown = tidy_markdown(f"{arxiv_header(meta, abs_url)}\n\n---\n\n{source}\n\n{document.markdown}")
        document.text_len = visible_len(document.markdown)
        document.title = meta.title
        document.origin = f"arXiv 的 {label}"
        document.notes[:0] = notes
        kept = {key: value for key, value in document.meta.items() if key == "pages"}
        authors = "、".join(meta.authors[:3]) + (" 等" if len(meta.authors) > 3 else "")
        document.meta = {**kept, "site": "arXiv", **({"date": meta.history[0][1]} if meta.history else {}), **({"author": authors} if authors else {})}
        return document

    async def _npm(self, url: str, name: str, wanted: str | None) -> Document | None:
        encoded = quote(name, safe="@")
        packument = await self._json(f"https://registry.npmjs.org/{encoded}", timeout=20.0, attempts=1)  # 版本多的包这份文档有几 MB
        notes: list[str] = []
        if not isinstance(packument, dict) or not packument.get("name"):
            # 版本特别多的包，完整文档可能大到读不完：退而只取一个版本的信息（没有 README）
            packument = await self._json(f"https://registry.npmjs.org/{encoded}/{quote(wanted or 'latest', safe='')}")
            if not isinstance(packument, dict) or not packument.get("name"):
                return None
            notes.append("这个包的完整信息过大，只读取了单个版本的信息")
        markdown, more = await asyncio.to_thread(npm_markdown, packument, wanted)
        notes[:0] = ["npmjs.com 的页面对程序访问要求人机验证，这里读取的是 npm 官方 registry 接口里的同一份包信息"]
        notes.extend(more)
        tab = (parse_qs(urlsplit(url).query).get("activeTab") or [""])[0]
        if tab == "code":
            notes.append("页面上的“Code”标签页（文件列表）不在接口返回的内容里")
        return _api_document(
            url, kind="package", extractor="npm", title=str(packument.get("name")), markdown=markdown,
            origin="npm 官方 registry 接口", notes=notes, meta={"site": "npm"},
        )  # fmt: skip

    async def _stackexchange(self, url: str, site: str, what: str, number: int) -> Document | None:
        if time.monotonic() < self._se_paused_until:
            return None
        base = "https://api.stackexchange.com/2.3"
        tail = f"site={quote(site, safe='')}&filter=withbody"
        if self.settings.stackexchange_key:
            tail += "&key=" + quote(self.settings.stackexchange_key, safe="")
        if what == "answer":
            data = await self._se_call(f"{base}/answers/{number}?{tail}")
            items = (data or {}).get("items") or []
            if not items or not items[0].get("question_id"):
                return None
            number = int(items[0]["question_id"])
        asked, replied = await asyncio.gather(
            self._se_call(f"{base}/questions/{number}?{tail}"),
            self._se_call(f"{base}/questions/{number}/answers?{tail}&sort=votes&order=desc&pagesize=20"),
        )
        questions = (asked or {}).get("items") or []
        if not questions:
            return None
        question = questions[0]
        answers = (replied or {}).get("items") or []
        markdown = await asyncio.to_thread(stackexchange_markdown, question, answers)
        notes = [f"{site} 的页面对程序访问要求人机验证，这里读取的是 Stack Exchange 官方接口里的同一个问题和回答"]
        total = int(question.get("answer_count") or len(answers))
        if replied is None:
            notes.append("回答没有取到（接口暂时不可用），以下只有问题本身")
        elif total > len(answers):
            notes.append(f"共 {total} 个回答，这里是得分最高的 {len(answers)} 个")
        return _api_document(
            url, kind="qa", extractor="stackexchange", title=html_lib.unescape(str(question.get("title") or "")), markdown=markdown,
            origin="Stack Exchange 官方接口", notes=notes,
            meta={"site": site, "date": _day(question.get("creation_date")), "author": html_lib.unescape(str((question.get("owner") or {}).get("display_name") or ""))},
        )  # fmt: skip

    async def _se_call(self, url: str) -> dict[str, Any] | None:
        status, body, _ = await self._get(url)
        try:
            data = json.loads(body) if body else {}
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            return None
        if data.get("backoff"):
            self._se_paused_until = time.monotonic() + float(data["backoff"]) + 1.0
        if status != 200 or data.get("error_id"):
            # 被限流或当日额度用完：停一阵，这期间走普通页面抓取。
            # 参数不对（比如这个域名不是接口认识的站点）也是 400，但那只是这一个地址的问题，不用停
            if status in (429, 502, 503) or data.get("error_id") in (502, 503):
                self._se_paused_until = max(self._se_paused_until, time.monotonic() + 600.0)
            return None
        if isinstance(data.get("quota_remaining"), int) and data["quota_remaining"] <= 2:
            self._se_paused_until = max(self._se_paused_until, time.monotonic() + 3600.0)
        return data

    # ------------------------------------------------------------------ 论文页的兜底

    async def fallback(self, url: str, failed: Document, *, mode: str, render: str) -> Document | None:
        """页面没抓到时的补救。目前只处理论文页；不适用或补救也失败时返回 None。"""
        ref = paper_ref(url)
        if ref is None:
            return None
        try:
            async with asyncio.timeout(25):
                paper = await self._paper(ref)
        except TimeoutError:
            paper = None
        except Exception:  # noqa: BLE001
            log.exception("查询论文题录出错：%s", url)
            paper = None
        if paper is None or not paper.title:
            return None
        fulltext, source = "", ""
        try:
            async with asyncio.timeout(45):
                fulltext, source = await self._paper_fulltext(paper, _host(url), mode, render)
        except TimeoutError:
            log.info("读取开放获取全文超时：%s", url)
        except Exception:  # noqa: BLE001
            log.exception("读取开放获取全文出错：%s", url)
        why = describe_failure(failed)
        notes = [f"出版方页面没有读到（{why}），以下题录和摘要取自开放学术数据（{'、'.join(paper.sources)}）"]
        partial = ""
        if fulltext:
            notes.append(f"全文取自这篇论文的开放获取版本：{source}")
            if "arXiv" in source:
                notes.append("预印本与正式发表的版本可能有出入")
        elif paper.abstract:
            partial = "没有找到这篇论文可公开获取的全文，以下只有题录和摘要。"
        else:
            partial = "开放数据里只有这篇论文的题录，没有摘要和全文。"
        meta = {key: value for key, value in (("site", paper.venue), ("date", paper.date), ("author", "、".join(paper.authors[:3]))) if value}
        return _api_document(
            url, kind="paper", extractor="paper-full" if fulltext else "paper-abstract", title=paper.title,
            markdown=paper_markdown(paper, fulltext, source), origin="开放学术数据接口", notes=notes, meta=meta,
            partial=partial, status=failed.status, status_text=f"原页面没有读到（{why}）",
        )  # fmt: skip

    async def _paper(self, ref: PaperRef) -> Paper | None:
        if ref.epmc:
            source, number = ref.epmc

            async def from_epmc() -> Paper | None:
                return await self._epmc(f"EXT_ID:{number} AND SRC:{source}")

            async def from_openalex() -> Paper | None:
                key = f"pmid:{number}" if source == "MED" else f"pmcid:{number}"
                found = await self._json(self._polite(f"https://api.openalex.org/works/{key}", openalex=True))
                return paper_from_openalex(found) if isinstance(found, dict) and found.get("id") else None

            if source in ("MED", "PMC"):
                return await _staggered(from_epmc, from_openalex, delay=4.0)
            return await from_epmc()
        work: dict[str, Any] | None = None
        doi = ref.doi
        if ref.pii:
            data = await self._json(self._polite(f"https://api.crossref.org/works?filter=alternative-id:{quote(ref.pii, safe='')}&rows=1&select=DOI"))
            items = ((data or {}).get("message") or {}).get("items") or []
            doi = str(items[0].get("DOI") or "").lower() if items else None
        elif ref.locate:
            data = await self._json(self._polite(f"https://api.openalex.org/works?filter={quote(ref.locate, safe=':,/.')}&per-page=2", openalex=True))
            results = (data or {}).get("results") or []
            if len(results) != 1 or not same_paper(results[0], ref):  # 必须唯一命中且核对无误，宁可不给也不能给错论文
                return None
            work = results[0]
        if work is None:
            if not doi:
                return None
            # 地址里 DOI 后面可能还跟着别的路径段，查不到时去掉末段再试
            for candidate in _doi_candidates(doi):
                found = await self._json(self._polite(f"https://api.openalex.org/works/doi:{quote(candidate, safe='/:')}", openalex=True))
                if isinstance(found, dict) and found.get("id"):
                    work, doi = found, candidate
                    break
        paper = paper_from_openalex(work) if work is not None else Paper(doi=doi or "")
        if work is None or not paper.abstract:
            target = paper.doi or doi
            if target:
                data = await self._json(self._polite(f"https://api.crossref.org/works/{quote(target, safe='/')}"))
                message = (data or {}).get("message")
                if isinstance(message, dict):
                    merge_crossref(paper, message)
        return paper if paper.title else None

    async def _epmc(self, query: str) -> Paper | None:
        # 这个接口在有些网络下要十几秒才返回，所以给足时间只试一次（调用方另有 OpenAlex 作后备）
        data = await self._json(
            f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?query={quote(query)}&resultType=core&format=json&pageSize=1",
            timeout=22.0, attempts=1,
        )  # fmt: skip
        results = ((data or {}).get("resultList") or {}).get("result") or []
        return paper_from_epmc(results[0]) if results else None

    async def _paper_fulltext(self, paper: Paper, page_host: str, mode: str, render: str) -> tuple[str, str]:
        page_mode = "main" if mode == "raw" else mode

        async def from_page(link: str, label: str) -> tuple[str, str] | None:
            try:
                document = await asyncio.wait_for(self._fetch_page(link, page_mode, render), timeout=30)
            except (TimeoutError, FetchError, BlockedAddressError):
                return None
            if document.state == "ok" and document.text_len >= 3000 and document.kind in ("html", "pdf", "markdown", "text"):
                return document.markdown, f"{label}（{document.final_url}）"
            return None

        if paper.pmcid:

            async def from_xml() -> tuple[str, str] | None:
                status, body, charset = await self._get(
                    f"https://www.ebi.ac.uk/europepmc/webservices/rest/{paper.pmcid}/fullTextXML", accept="application/xml", timeout=30.0, attempts=1
                )
                if status != 200 or not body:
                    return None
                xml, _ = decode_text(body, charset)
                markdown = await asyncio.to_thread(jats_to_markdown, xml)
                return (markdown, f"Europe PMC 收录的开放获取全文（{paper.pmcid}）") if visible_len(markdown) >= 2000 else None

            async def from_pmc_page() -> tuple[str, str] | None:
                return await from_page(f"https://pmc.ncbi.nlm.nih.gov/articles/{paper.pmcid}/", f"PubMed Central（{paper.pmcid}）")

            if page_host in ("pmc.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov"):
                found = await from_xml()  # 所请求的就是 PubMed Central 的页面，它刚失败过
            else:
                found = await _staggered(from_xml, from_pmc_page, delay=6.0)
            if found:
                return found
        candidates: list[tuple[str, str]] = []
        if paper.arxiv and page_host != "arxiv.org":
            candidates.append((f"https://arxiv.org/html/{paper.arxiv}", f"arXiv 预印本 {paper.arxiv}"))
            candidates.append((f"https://arxiv.org/pdf/{paper.arxiv}", f"arXiv 预印本 {paper.arxiv}"))
        skip = {page_host, "doi.org", "arxiv.org", "ncbi.nlm.nih.gov", "pmc.ncbi.nlm.nih.gov", "europepmc.org", "pubmed.ncbi.nlm.nih.gov"}
        others = [(link, label) for label, link in paper.links if _host(link) not in skip]
        candidates.extend(others[:2])
        for link, label in candidates[:4]:
            found = await from_page(link, label)
            if found:
                return found
        return "", ""


async def _staggered(primary: Callable[[], Awaitable[T | None]], backup: Callable[[], Awaitable[T | None]], *, delay: float) -> T | None:
    """同一份数据的两个来源：先问 primary，它 delay 秒内没给出结果就同时问 backup，谁先给出可用结果用谁。

    开放数据接口的响应速度因网络而异（同一个接口快时不到一秒，慢时二十秒），不能把时间都押在一个上面。
    """
    tasks = [asyncio.ensure_future(primary())]

    def outcome(task: asyncio.Future) -> T | None:
        return None if task.cancelled() or task.exception() is not None else task.result()

    try:
        done, _ = await asyncio.wait(tasks, timeout=delay)
        if done:
            return outcome(tasks[0]) or await backup()
        tasks.append(asyncio.ensure_future(backup()))
        pending = set(tasks)
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                result = outcome(task)
                if result:
                    return result
        return None
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()


def _doi_candidates(doi: str) -> list[str]:
    candidates = [doi]
    parts = doi.split("/")
    while len(parts) > 2 and len(candidates) < 3:
        parts = parts[:-1]
        candidates.append("/".join(parts))
    return candidates


def _api_document(
    url: str, *, kind: str, extractor: str, title: str, markdown: str, origin: str, notes: list[str],
    meta: dict[str, str] | None = None, partial: str = "", status: int = 200, status_text: str = "已从接口读取",
) -> Document:  # fmt: skip
    return Document(
        requested_url=url,
        final_url=url,
        status=status,
        via="api",
        kind=kind,
        state="ok",
        title=title or None,
        markdown=markdown,
        extractor=extractor,
        text_len=visible_len(markdown),
        notes=notes,
        meta={key: value for key, value in (meta or {}).items() if value},
        size=len(markdown.encode("utf-8")),
        origin=origin,
        status_text=status_text,
        partial=partial,
    )
