"""内容提取：HTML → Markdown（正文 / 整页），以及 PDF、JSON、图片。

正文提取的思路：trafilatura 很擅长判断"哪些文字是正文"，但它输出的 Markdown 会丢标题层级和
代码语言标注；直接把整页转 Markdown 结构完整，但全是导航噪音。所以这里让 trafilatura 只当
裁判：拿它的纯文本结果回到原始 DOM 里定位出包含这些文字的最小容器，再把这个容器原样转成
Markdown。定位失败或结果可疑时，退回 trafilatura 自己的 Markdown。
"""

from __future__ import annotations

import bisect
import io
import json
import logging
import re
import time
import warnings
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import urljoin

import trafilatura
from bs4 import BeautifulSoup, NavigableString, Tag, XMLParsedAsHTMLWarning
from bs4.element import PreformattedString
from markdownify import markdownify

from .formulas import normalize_latexml, normalize_math

# 有些站点把 XML 当 HTML 发出来，照常按 HTML 解析即可
warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

# trafilatura 遇到空页面或畸形页面会打 ERROR 日志，这些情况这里都有兜底，不需要它出声
logging.getLogger("trafilatura").setLevel(logging.CRITICAL)

ANCHOR_MARK = "⟦WFANCHOR⟧"

_WS = re.compile(r"[\s​‌‍⁠﻿]+")
_ZERO_WIDTH = re.compile(r"[​‌‍⁠﻿]")

_STRIP_TAGS = (
    "script", "style", "noscript", "template", "iframe", "canvas", "svg", "object", "embed",
    "link", "meta", "head", "select", "textarea", "input", "button",
)  # fmt: skip
_JUNK_TAGS = ("nav", "aside", "footer", "form", "dialog", "menu")
_JUNK_CLASS = re.compile(
    r"(?:^|[\s_-])(comments?|share|sharing|social|related|recommend\w*|advert\w*|ads?|sidebar|side-bar"
    r"|breadcrumbs?|pagination|pager|toolbar|tool-bar|popup|modal|cookie|subscribe|newsletter|copyright"
    r"|footer|topbar|navbar|nav|menu|toc|catalog|login|signup|sign-up|feedback|reward|donate|qrcode"
    r"|author-info|follow|disclaimer)(?:$|[\s_-])",
    re.I,
)
_LINE_NUMBER_SELECTOR = (
    "td.gutter, td.hljs-ln-numbers, td.linenos, td.blob-num, td.line-numbers, "
    ".line-numbers-rows, .pre-numbering, .linenodiv, span.lineno, span.line-number"
)
_LAZY_IMG_ATTRS = ("data-src", "data-original", "data-lazy-src", "data-actualsrc", "data-original-src", "data-lazyload")

_LANG_PREFIX = re.compile(
    r"(?:\blanguage[-_:]|\blang[-_:]|\bhighlight-source-|\bhighlight-text-|\bhighlight-|\bbrush:\s*|\bsourceCode\s+)"
    r"([A-Za-z0-9+#.]+)",
    re.I,
)
# 命中的文字如果位于这些区域，视为页面其他位置的重复文字（如导航里的标题），不参与正文定位
_STRAY_TAGS = ("nav", "aside", "footer", "menu", "dialog")
_STRAY_CLASS = re.compile(
    r"(?:^|[\s_-])(nav|navbar|menu|breadcrumbs?|sidebar|side-bar|footer|toc|catalog|related|recommend\w*|hot|rank\w*)"
    r"(?:$|[\s_-])",
    re.I,
)
_CODE_WRAPPER = re.compile(r"code|highlight|example|snippet|prism|shiki|language-|sourceCode", re.I)
_CODE_LABELS = {"copy", "copied", "copycode", "复制", "复制代码", "已复制", "拷贝", "运行", "run"}
_KNOWN_LANGS = {
    "python", "py", "javascript", "js", "typescript", "ts", "jsx", "tsx", "java", "go", "golang", "rust", "c",
    "cpp", "csharp", "cs", "php", "ruby", "rb", "swift", "kotlin", "sql", "bash", "shell", "sh", "zsh",
    "powershell", "json", "yaml", "yml", "toml", "xml", "html", "css", "scss", "less", "markdown", "md",
    "diff", "dockerfile", "docker", "nginx", "ini", "lua", "perl", "r", "scala", "dart", "vue", "graphql",
    "makefile", "cmake", "plaintext", "text", "http", "protobuf", "groovy", "matlab", "objectivec", "console",
}  # fmt: skip
_NOT_LANGS = {
    "hljs", "highlight", "notranslate", "prettyprint", "linenums", "line-numbers", "code", "prism", "copy", "none",
    "default", "source", "text", "numbers", "wrapper", "container", "block", "content",
}  # fmt: skip


@dataclass
class Extracted:
    markdown: str
    title: str | None = None
    extractor: str = ""
    text_len: int = 0  # 可见文字数（去空白、去链接地址），用于判断内容是否过少
    meta: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    anchor_offset: int | None = None
    image: tuple[bytes, str] | None = None  # (数据, 格式)


# --------------------------------------------------------------------------- 工具函数


def visible_len(markdown: str) -> int:
    text = re.sub(r"\]\([^)\s]*\)", "]", markdown)
    text = re.sub(r"[#>*`|\[\]\-_=~]+", "", text)
    return len(_WS.sub("", text))


def tidy_markdown(markdown: str) -> str:
    text = _ZERO_WIDTH.sub("", markdown.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " "))
    text = re.sub(r"!?\[\s*\]\([^)]*\)", "", text)  # 没有文字的链接和图片
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _take_anchor(markdown: str) -> tuple[str, int | None]:
    """去掉锚点标记，返回 (文本, 锚点所在行的起始下标)。"""
    pos = markdown.find(ANCHOR_MARK)
    if pos < 0:
        return markdown, None
    before, after = markdown[:pos], markdown[pos + len(ANCHOR_MARK) :].replace(ANCHOR_MARK, "")
    if not before.strip():
        return after.lstrip(), 0
    if before.endswith("\n"):
        # 标记独占一行（目标是块级元素）：前后各留一个空行，偏移指向标记之后的内容
        head = before.rstrip() + "\n\n"
        return head + after.lstrip(), len(head)
    # 标记在一行文字中间（目标是行内元素）：偏移指向这一行的开头
    cleaned = before + after
    return cleaned, cleaned.rfind("\n", 0, pos) + 1


def _code_language(el: Tag) -> str:
    code = el.find("code")
    for node in (code, el):
        if isinstance(node, Tag):
            for cls in node.get("class") or []:
                if cls.startswith("language-"):
                    return cls[len("language-") :]
    return ""


def _to_markdown(html: str) -> str:
    return markdownify(
        html,
        heading_style="ATX",
        bullets="-",
        escape_asterisks=False,
        escape_underscores=False,
        escape_misc=False,
        autolinks=False,
        table_infer_header=True,
        sup_symbol="^",
        sub_symbol="~",
        code_language_callback=_code_language,
    )


# --------------------------------------------------------------------------- DOM 预处理


def _detect_language(pre: Tag) -> str:
    candidates: list[Tag] = [pre]
    code = pre.find("code")
    if isinstance(code, Tag):
        candidates.insert(0, code)
    parent = pre.parent
    for _ in range(3):
        if isinstance(parent, Tag):
            candidates.append(parent)
            parent = parent.parent
    for node in candidates:
        for attr in ("data-lang", "data-language", "lang"):
            value = node.get(attr)
            if isinstance(value, str) and 0 < len(value) <= 20 and value.lower() not in _NOT_LANGS and node is not candidates[-1]:
                return value.lower()
        classes = node.get("class") or []
        for match in _LANG_PREFIX.finditer(" ".join(classes)):
            name = match.group(1).lower().rstrip(".")
            if name and name not in _NOT_LANGS:
                return name
        for cls in classes:
            if cls.lower() in _KNOWN_LANGS:
                return cls.lower()
    return ""


def _drop_code_labels(pre: Tag, language: str) -> None:
    """删掉代码块外壳里的"语言名""复制"之类的小标签，保留文件名等有信息量的标题。"""
    wrapper = pre.parent
    for _ in range(2):
        if not isinstance(wrapper, Tag) or not _CODE_WRAPPER.search(" ".join(wrapper.get("class") or [])):
            return
        for sibling in list(wrapper.find_all(True, recursive=False)):
            if sibling is pre or sibling.find("pre") or pre in sibling.descendants:
                continue
            label = _WS.sub("", sibling.get_text()).lower()
            if len(label) <= 20 and (not label or label == language or label in _CODE_LABELS or label in _KNOWN_LANGS):
                sibling.decompose()
        wrapper = wrapper.parent


def _normalize_code_blocks(root: Tag, soup: BeautifulSoup) -> None:
    """把各种高亮器生成的代码块统一成 <pre><code class="language-x">纯文本</code></pre>。"""
    for gutter in root.select(_LINE_NUMBER_SELECTOR):
        gutter.decompose()
    for pre in list(root.find_all("pre")):
        if pre.parent is None:
            continue
        language = _detect_language(pre)
        _drop_code_labels(pre, language)
        for br in pre.find_all("br"):
            br.replace_with("\n")
        # 有些高亮器把每一行放进块级元素且不带换行符
        for line in pre.find_all(["div", "p", "li", "tr"]):
            if not line.find(["div", "p", "li", "tr"]):
                line.append("\n")
        text = pre.get_text()
        text = text.replace(" ", " ").strip("\n")
        new_pre = soup.new_tag("pre")
        new_code = soup.new_tag("code")
        if language:
            new_code["class"] = [f"language-{language}"]
        new_code.string = text
        new_pre.append(new_code)
        # 代码被包在只为排版用的表格里时，用代码块替换整张表
        target: Tag = pre
        ancestor = pre.parent
        for _ in range(5):
            if not isinstance(ancestor, Tag) or ancestor is root:
                break
            if ancestor.name == "table" and len(ancestor.find_all("pre")) <= 1:
                target = ancestor
                break
            ancestor = ancestor.parent
        target.replace_with(new_pre)


def _absolutize(root: Tag, base_url: str) -> None:
    # 标题里的链接几乎都是指向自身的锚点：纯符号的（¶、#）整个删掉，其余只留文字
    for heading in root.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
        for a in heading.find_all("a"):
            label = _WS.sub("", a.get_text())
            classes = " ".join(a.get("class") or [])
            if len(label) <= 1 or re.search(r"anchor|headerlink|permalink|hash-link", classes, re.I):
                a.decompose()
            else:
                a.unwrap()
    for a in root.find_all("a"):
        href = a.get("href")
        if not isinstance(href, str):
            continue
        href = href.strip()
        if href.lower().startswith(("javascript:", "vbscript:")) or href.lower() in ("", "#", "mailto:", "tel:"):
            a.unwrap()
            continue
        if not href.lower().startswith(("mailto:", "tel:", "data:")):
            try:
                a["href"] = urljoin(base_url, href)
            except ValueError:
                pass
        if a.has_attr("title"):
            del a["title"]
    for img in root.find_all("img"):
        src = img.get("src")
        src = src.strip() if isinstance(src, str) else ""
        if not src or src.startswith("data:") or re.search(r"(placeholder|loading|blank|spacer|grey|1x1)", src, re.I):
            for attr in _LAZY_IMG_ATTRS:
                lazy = img.get(attr)
                if isinstance(lazy, str) and lazy.strip() and not lazy.startswith("data:"):
                    src = lazy.strip()
                    break
        if not src or src.startswith("data:"):
            img.decompose()
            continue
        if _is_tiny(img):
            img.decompose()
            continue
        try:
            img["src"] = urljoin(base_url, src)
        except ValueError:
            pass
        if img.has_attr("title"):
            del img["title"]


def _is_tiny(img: Tag) -> bool:
    for attr in ("width", "height"):
        value = img.get(attr)
        if isinstance(value, str):
            digits = re.match(r"\s*(\d+)", value)
            if digits and int(digits.group(1)) <= 32:
                return True
    return False


def _parse(html: str) -> tuple[BeautifulSoup, Tag, str | None]:
    soup = BeautifulSoup(html, "lxml")
    base_tag = soup.find("base", href=True)
    base_href = base_tag["href"] if isinstance(base_tag, Tag) and isinstance(base_tag.get("href"), str) else None
    for node in soup.find_all(string=lambda s: isinstance(s, PreformattedString)):
        node.extract()
    for tag in soup.find_all(_STRIP_TAGS):
        if tag.name == "head":
            continue
        tag.decompose()
    body = soup.body or soup
    return soup, body, base_href  # type: ignore[return-value]


def _page_title(html: str) -> str | None:
    match = re.search(r"<title[^>]*>(.*?)</title>", html[:200_000], re.I | re.S)
    if not match:
        return None
    title = re.sub(r"\s+", " ", BeautifulSoup(match.group(1), "html.parser").get_text()).strip()
    return title or None


_DATE_FIELD = (
    r"article:published_time|og:article:published_time|og:release_date|datePublished|pubdate|publishdate"
    r"|publish_date|publish-date|DC\.date(?:\.issued)?|dcterms\.created|weibo:article:create_at"
)
_DATE_PATTERNS = (
    re.compile(rf"<meta[^>]+(?:property|name|itemprop)\s*=\s*[\"']?(?:{_DATE_FIELD})[\"']?[^>]*?content\s*=\s*[\"']([^\"']+)", re.I),
    re.compile(rf"<meta[^>]+content\s*=\s*[\"']([^\"']+)[\"'][^>]*?(?:property|name|itemprop)\s*=\s*[\"']?(?:{_DATE_FIELD})\b", re.I),
    re.compile(r"\"datePublished\"\s*:\s*\"([^\"]+)\""),
)
_DATE_VALUE = re.compile(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")


def _published_date(html: str) -> str | None:
    """只认页面里明确标注为"发布日期"的字段。

    通用的日期猜测（从正文、版权声明里找）经常给出离谱的结果，而一个错的日期比没有日期更糟。
    """
    head = html[:400_000]
    for pattern in _DATE_PATTERNS:
        match = pattern.search(head)
        if not match:
            continue
        value = _DATE_VALUE.search(match.group(1))
        if not value:
            continue
        year, month, day = (int(part) for part in value.groups())
        if 1990 <= year <= time.gmtime().tm_year + 1 and 1 <= month <= 12 and 1 <= day <= 31:
            return f"{year:04d}-{month:02d}-{day:02d}"
    return None


def _mark_anchor(root: Tag, anchor: str | None) -> None:
    if not anchor:
        return
    target = root.find(id=anchor) or root.find("a", attrs={"name": anchor})
    if isinstance(target, Tag):
        target.insert_before(NavigableString(ANCHOR_MARK))


_HAS_MATH = re.compile(r"<math[\s>]", re.I)


def _normalize_formulas(root: Tag, soup: BeautifulSoup, html: str) -> None:
    """公式换成 TeX 源码；LaTeXML 生成的论文页（arXiv 的 HTML 全文页、ar5iv）另作整理。绝大多数页面两样都没有。"""
    if "ltx_" in html:
        normalize_latexml(root, soup)
    if _HAS_MATH.search(html):
        normalize_math(root, soup)


def _squash(text: str) -> str:
    """只留文字和数字，用来比较两段文字是不是同一句话：不受空白、标点、上下标记号的影响。"""
    return re.sub(r"[\W_]+", "", text).lower()


def _has_title(head: str, title: str) -> bool:
    """正文开头（head）是不是已经有这个标题了。

    原样出现在开头这一段里就算有。此外，页面标题和正文里的标题常常不是逐字相同：正文里的带着代码或上下标的
    记号，带公式的标题在 <title> 里是一串乱掉的符号。所以再看两样：有没有哪一行只比文字和数字时以这个标题开头；
    有没有哪一行标题包含了页面标题的大部分词。
    """
    if _WS.sub("", title)[:30] in _WS.sub("", head):
        return True
    key = _squash(title)[:30]
    if not key:
        return False
    if any(_squash(line).startswith(key) for line in head.splitlines()):
        return True
    words = set(re.findall(r"\w{3,}", title.lower()))
    if len(words) < 3:
        return False
    return any(len(words & set(re.findall(r"\w{3,}", line.lower()))) >= 0.7 * len(words) for line in head.splitlines() if line.startswith("#"))


# --------------------------------------------------------------------------- 正文容器定位


def _text_index(root: Tag) -> tuple[str, list[int], list[NavigableString]]:
    parts: list[str] = []
    starts: list[int] = []
    nodes: list[NavigableString] = []
    pos = 0
    for node in root.descendants:
        if isinstance(node, NavigableString) and not isinstance(node, PreformattedString):
            text = _WS.sub("", str(node))
            if text:
                starts.append(pos)
                nodes.append(node)
                parts.append(text)
                pos += len(text)
    return "".join(parts), starts, nodes


def _reference_keys(reference: str, *, key_len: int = 20, max_keys: int = 80, stride: int = 240) -> list[str]:
    """从参考正文里取若干个定长片段，用来回到 DOM 里定位。

    每行开头取一个；长段落里每隔 stride 个字再取一个，这样只有一两个大段落的文章也有足够的片段。
    表格行里的竖线和公式转写（反斜杠）在 DOM 文字里不存在，要避开。
    """
    keys: list[str] = []
    for raw in reference.splitlines():
        line = _WS.sub("", re.sub(r"^[\s\-*•#>]+", "", raw).replace("|", ""))
        if len(line) < key_len or not line.strip("-:"):
            continue
        for start in range(0, len(line) - key_len + 1, stride):
            key = line[start : start + key_len]
            if "\\" not in key:
                keys.append(key)
    if len(keys) > max_keys:
        step = len(keys) / max_keys
        keys = [keys[int(i * step)] for i in range(max_keys)]
    return keys


def _link_density(el: Tag) -> float:
    total = len(_WS.sub("", el.get_text()))
    if not total:
        return 0.0
    linked = sum(len(_WS.sub("", a.get_text())) for a in el.find_all("a"))
    return linked / total


def _is_stray(el: Tag, main_text_len: int) -> bool:
    """这个元素是不是导航、侧栏之类的"旁支"：里面即使命中了正文文字，也只是重复出现的标题等。"""
    if el.name in _STRAY_TAGS:
        return True
    label = " ".join([*(el.get("class") or []), str(el.get("id") or "")])
    if label.strip() and _STRAY_CLASS.search(label):
        return True
    size = len(_WS.sub("", el.get_text()))
    return size < 0.3 * main_text_len and _link_density(el) > 0.6


def _locate_container(body: Tag, reference: str) -> tuple[Tag | None, Counter[int]]:
    """返回包含正文参考文字的最小元素，以及每个元素包含的命中数。

    从 body 往下走：只要命中的文字全都落在同一个子元素里就继续深入；如果还有命中落在别的子元素，
    仅当那些子元素是导航、侧栏这类旁支时才忽略它们。不能按"大部分命中"来深入——那样开头的导语
    小节常常因为和主体不在同一个父元素里而被丢掉。
    """
    keys = _reference_keys(reference)
    counts: Counter[int] = Counter()
    if len(keys) < 3:
        return None, counts
    full, starts, nodes = _text_index(body)
    matched = 0
    cursor = 0
    for key in keys:
        pos = full.find(key, cursor)
        if pos < 0:
            pos = full.find(key)
        elif pos >= cursor:
            cursor = pos
        if pos < 0:
            continue
        node = nodes[bisect.bisect_right(starts, pos) - 1]
        matched += 1
        for ancestor in node.parents:
            counts[id(ancestor)] += 1
    if matched < 3 or matched < 0.5 * len(keys):
        return None, counts
    node: Tag = body
    while True:
        holders = [c for c in node.children if isinstance(c, Tag) and counts.get(id(c), 0) > 0]
        if not holders:
            return node, counts
        held = sum(counts[id(c)] for c in holders)
        if held < counts.get(id(node), held):
            return node, counts  # 有命中直接位于当前元素自身的文字里
        best = max(holders, key=lambda c: counts[id(c)])
        others = [c for c in holders if c is not best]
        if others:
            if counts[id(best)] < 0.6 * held:
                return node, counts
            best_len = len(_WS.sub("", best.get_text()))
            if not all(_is_stray(c, best_len) for c in others):
                return node, counts
        node = best


def _prune_junk(container: Tag, counts: Counter[int]) -> None:
    total = len(_WS.sub("", container.get_text())) or 1
    for el in list(container.find_all(True)):
        if el.parent is None or counts.get(id(el), 0) > 0:
            continue
        junk = el.name in _JUNK_TAGS
        if not junk:
            label = " ".join([*(el.get("class") or []), str(el.get("id") or "")])
            junk = bool(label.strip()) and bool(_JUNK_CLASS.search(label))
        if junk and len(_WS.sub("", el.get_text())) < 0.4 * total:
            el.decompose()


def _container_html(container: Tag) -> str:
    if container.name in ("td", "th", "tr", "tbody", "thead", "li", "dd", "dt", "body", "html", "[document]"):
        return container.decode_contents()
    return str(container)


# --------------------------------------------------------------------------- HTML 入口


def extract_html(html: str, url: str, *, mode: str = "main", anchor: str | None = None) -> Extracted:
    """mode: main（正文）| full（整页）。"""
    if mode == "full":
        return _extract_full(html, url, anchor=anchor, drop_junk_tags=False)

    reference = None
    try:
        reference = trafilatura.bare_extraction(
            html, url=url, favor_recall=True, include_tables=True, include_comments=False, with_metadata=True
        )
    except Exception:  # noqa: BLE001 —— 提取库对畸形页面可能抛任何异常
        reference = None
    ref_text = (getattr(reference, "text", None) or "") if reference is not None else ""
    ref_len = len(_WS.sub("", ref_text))
    meta: dict[str, str] = {}
    title = None
    if reference is not None:
        title = getattr(reference, "title", None) or None
        for key, attr in (("site", "sitename"), ("author", "author"), ("description", "description")):
            value = getattr(reference, attr, None)
            if value:
                meta[key] = str(value)
    published = _published_date(html)
    if published:
        meta["date"] = published
    title = title or _page_title(html)

    result: Extracted | None = None
    if ref_len >= 120:
        result = _extract_container(html, url, ref_text, ref_len, anchor)
        if result is None:
            fallback = None
            try:
                fallback = trafilatura.extract(
                    html, url=url, output_format="markdown", favor_recall=True, include_tables=True,
                    include_links=True, include_formatting=True, include_comments=False,
                )  # fmt: skip
            except Exception:  # noqa: BLE001
                fallback = None
            if fallback:
                markdown = tidy_markdown(fallback)
                result = Extracted(markdown=markdown, extractor="trafilatura", text_len=visible_len(markdown))

    if result is None or result.text_len < 400:
        # 正文很少：可能是列表页、导航页，也可能是 JS 空壳。给出去掉导航类标签后的整页，由上层判断是否要渲染
        full = _extract_full(html, url, anchor=anchor, drop_junk_tags=True)
        if result is None or full.text_len >= 2 * max(result.text_len, 1):
            full.extractor = "full-auto"
            result = full

    result.title = title
    result.meta = meta
    if title and not _has_title(result.markdown[:600], title):  # 正文开头没有标题时补上
        shift = len(f"# {title}\n\n")
        result.markdown = f"# {title}\n\n{result.markdown}"
        if result.anchor_offset is not None:
            result.anchor_offset += shift
        result.text_len = visible_len(result.markdown)
    return result


def _extract_container(html: str, url: str, ref_text: str, ref_len: int, anchor: str | None) -> Extracted | None:
    soup, body, base_href = _parse(html)
    container, counts = _locate_container(body, ref_text)
    if container is None:
        return None
    _prune_junk(container, counts)
    _normalize_formulas(container, soup, html)
    _normalize_code_blocks(container, soup)
    _absolutize(container, urljoin(url, base_href) if base_href else url)
    _mark_anchor(container, anchor)
    markdown, anchor_offset = _take_anchor(tidy_markdown(_to_markdown(_container_html(container))))
    length = visible_len(markdown)
    if length < 0.6 * ref_len:
        return None  # 容器比参考正文小得多，说明定位偏了
    if length > 2.5 * ref_len + 2000:
        # 容器比参考正文大得多：如果多出来的主要是链接，说明把导航、推荐列表包进来了，不采用；
        # 如果是成段文字，更可能是参考正文自己漏了内容，仍然采用
        linked = sum(len(m.group(1)) for m in re.finditer(r"\[([^\]]*)\]\([^)]*\)", markdown))
        if linked > 0.3 * max(length, 1):
            return None
    return Extracted(markdown=markdown, extractor="container", text_len=length, anchor_offset=anchor_offset)


def html_to_markdown(html: str, base_url: str = "") -> str:
    """把一段 HTML 原样转成 Markdown（不做正文识别）。供站点接口返回的 HTML 片段、文档转换结果使用。"""
    soup, body, _ = _parse(html)
    _normalize_formulas(body, soup, html)
    _normalize_code_blocks(body, soup)
    _absolutize(body, base_url)
    return tidy_markdown(_to_markdown(body.decode_contents()))


def _extract_full(html: str, url: str, *, anchor: str | None, drop_junk_tags: bool) -> Extracted:
    soup, body, base_href = _parse(html)
    if drop_junk_tags:
        for tag in body.find_all(_JUNK_TAGS):
            if tag.parent is not None and tag.name != "form":
                tag.decompose()
    _normalize_formulas(body, soup, html)
    _normalize_code_blocks(body, soup)
    _absolutize(body, urljoin(url, base_href) if base_href else url)
    _mark_anchor(body, anchor)
    markdown, anchor_offset = _take_anchor(tidy_markdown(_to_markdown(body.decode_contents())))
    return Extracted(
        markdown=markdown,
        title=_page_title(html),
        extractor="full",
        text_len=visible_len(markdown),
        anchor_offset=anchor_offset,
    )


# --------------------------------------------------------------------------- 其他类型


def extract_markdown(text: str) -> Extracted:
    markdown = _ZERO_WIDTH.sub("", text.replace("\r\n", "\n").replace("\r", "\n")).strip()
    title = None
    front = re.match(r"---\n(.*?)\n---\n", markdown, re.S)
    if front:
        match = re.search(r"^title:\s*[\"']?(.+?)[\"']?\s*$", front.group(1), re.M)
        title = match.group(1) if match else None
    if not title:
        match = re.search(r"^#\s+(.+)$", markdown, re.M)
        title = match.group(1).strip() if match else None
    return Extracted(markdown=markdown, title=title, extractor="passthrough", text_len=visible_len(markdown))


def extract_text(text: str) -> Extracted:
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    return Extracted(markdown=cleaned, extractor="text", text_len=len(_WS.sub("", cleaned)))


def extract_json(text: str) -> Extracted:
    try:
        pretty = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
    except ValueError:
        pretty = text.strip()
    return Extracted(markdown=pretty, extractor="json", text_len=len(_WS.sub("", pretty)))


def extract_pdf(body: bytes, *, deadline_seconds: float = 60.0) -> Extracted:
    from pypdf import PdfReader

    notes: list[str] = []
    reader = PdfReader(io.BytesIO(body), strict=False)
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception:  # noqa: BLE001
            return Extracted(markdown="", extractor="pdf", notes=["PDF 已加密，无法提取文本"])
    total = len(reader.pages)
    parts: list[str] = []
    started = time.monotonic()
    done = 0
    for index in range(total):
        try:
            text = reader.pages[index].extract_text() or ""
        except Exception:  # noqa: BLE001 —— 单页损坏不影响其余页
            text = ""
        text = re.sub(r"[ \t]+\n", "\n", text.replace("\x00", "")).strip()
        if text:
            parts.append(f"## 第 {index + 1} 页\n\n{text}")
        done = index + 1
        if time.monotonic() - started > deadline_seconds:
            notes.append(f"PDF 共 {total} 页，提取超时，只包含前 {done} 页")
            break
    title = None
    try:
        raw_title = reader.metadata.title if reader.metadata else None
        title = raw_title.strip() if isinstance(raw_title, str) and raw_title.strip() else None
    except Exception:  # noqa: BLE001
        title = None
    markdown = "\n\n".join(parts)
    if not markdown:
        notes.append(f"PDF 共 {total} 页，但没有可提取的文本层（可能是扫描件）")
    return Extracted(
        markdown=markdown,
        title=title,
        extractor="pdf",
        text_len=len(_WS.sub("", markdown)),
        meta={"pages": str(total)},
        notes=notes,
    )


_PASSTHROUGH_IMAGE = {"image/png": "png", "image/jpeg": "jpeg", "image/gif": "gif", "image/webp": "webp"}


def extract_image(body: bytes, mime: str, *, max_side: int = 1568, max_passthrough: int = 1_500_000) -> Extracted:
    from PIL import Image

    try:
        image = Image.open(io.BytesIO(body))
        image.load()
    except Exception as exc:  # noqa: BLE001
        return Extracted(markdown="", extractor="image", notes=[f"图片无法解码：{type(exc).__name__}"])
    width, height = image.size
    source_format = (image.format or "").lower()
    info = f"图片 {width}×{height}，{source_format or mime}，{len(body):,} 字节"
    passthrough = _PASSTHROUGH_IMAGE.get(mime) or _PASSTHROUGH_IMAGE.get(f"image/{source_format}")
    if passthrough and len(body) <= max_passthrough and max(width, height) <= max_side:
        return Extracted(markdown=info, extractor="image", image=(body, passthrough))
    if getattr(image, "is_animated", False):
        image.seek(0)
    if max(width, height) > max_side:
        image.thumbnail((max_side, max_side))
    has_alpha = image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info)
    out = io.BytesIO()
    if has_alpha:
        image.convert("RGBA").save(out, "PNG", optimize=True)
        fmt = "png"
    else:
        image.convert("RGB").save(out, "JPEG", quality=85, optimize=True)
        fmt = "jpeg"
    info += f"（已缩放/转码为 {image.size[0]}×{image.size[1]} {fmt}）"
    return Extracted(markdown=info, extractor="image", image=(out.getvalue(), fmt))
