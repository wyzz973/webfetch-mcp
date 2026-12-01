"""JATS XML（期刊论文全文的通用交换格式）→ Markdown。

Europe PMC 的开放获取全文接口返回的就是这种格式。做法是把 JATS 的标签改写成对应的 HTML 标签，
再交给通用的 HTML → Markdown 转换；参考文献单独整理成编号列表。
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup, Tag

from .extract import _to_markdown, tidy_markdown

_WS = re.compile(r"\s+")
_UNWRAP = (
    "xref", "underline", "sc", "roman", "styled-content", "named-content", "alternatives", "table-wrap-group",
    "fig-group", "statement", "p-wrap", "email", "institution", "institution-wrap", "term-head", "def-head",
)  # fmt: skip
_DROP = ("graphic", "inline-graphic", "media", "object-id", "supplementary-material", "inline-supplementary-material", "permissions", "front-stub", "target")
_RENAME = {
    "italic": "em", "bold": "strong", "monospace": "code", "preformat": "pre", "disp-quote": "blockquote",
    "boxed-text": "blockquote", "list-item": "li", "break": "br", "fn": "div", "fn-group": "div",
    "table-wrap-foot": "div", "verse-group": "blockquote", "verse-line": "p", "attrib": "p", "app": "section",
}  # fmt: skip


def _text(node: Tag | None) -> str:
    """节点里的文字。相邻的块级子元素（小标题、段落）之间补空格，行内元素之间不补，免得标点前多出空格。"""
    if node is None:
        return ""
    blocks = node.find_all(["title", "p"], recursive=False)
    if blocks:
        return " ".join(part for part in (_WS.sub(" ", block.get_text()).strip() for block in blocks) if part)
    return _WS.sub(" ", node.get_text()).strip()


def _formula(node: Tag) -> str:
    tex = node.find("tex-math")
    if tex is not None:
        body = re.sub(r"\\documentclass.*?\\begin\{document\}|\\end\{document\}", "", tex.get_text(), flags=re.S).strip()
        return body.strip("$").strip()
    return _WS.sub(" ", node.get_text()).strip()


def _captioned(node: Tag, soup: BeautifulSoup) -> Tag:
    """图、表的"编号 + 说明"合成一段加粗开头的文字。"""
    label = _text(node.find("label", recursive=False))
    caption = _text(node.find("caption", recursive=False))
    para = soup.new_tag("p")
    if label:
        strong = soup.new_tag("strong")
        strong.string = label.rstrip(".") + "."
        para.append(strong)
        para.append(" ")
    para.append(caption)
    return para


def _to_html(root: Tag, soup: BeautifulSoup) -> None:
    for node in root.find_all(_DROP):
        node.decompose()
    for node in list(root.find_all(["disp-formula", "inline-formula"])):
        if node.parent is None:
            continue
        body = _formula(node)
        if node.name == "disp-formula":
            para = soup.new_tag("p")
            para.string = f"$$ {body} $$" if body else ""
            node.replace_with(para)
        else:
            node.replace_with(body)
    for fig in list(root.find_all("fig")):
        if fig.parent is not None:
            fig.replace_with(_captioned(fig, soup))
    for wrap in list(root.find_all("table-wrap")):
        if wrap.parent is None:
            continue
        box = soup.new_tag("div")
        box.append(_captioned(wrap, soup))
        for table in wrap.find_all("table"):
            box.append(table.extract())
        foot = wrap.find("table-wrap-foot")
        if foot is not None:
            note = soup.new_tag("p")
            note.string = _text(foot)
            box.append(note)
        wrap.replace_with(box)
    for node in root.find_all(_UNWRAP):
        node.unwrap()
    # 引用编号：<sup>1</sup><sup>,</sup><sup>2</sup> 这样的上标合并成 [1,2]
    for sup in list(root.find_all("sup")):
        if sup.parent is None:
            continue
        text = sup.get_text()
        following = sup.next_sibling
        while isinstance(following, Tag) and following.name == "sup":
            text += following.get_text()
            current, following = following, following.next_sibling
            current.decompose()
        compact = _WS.sub("", text)
        if re.fullmatch(r"[\d,;\-–—]+", compact):
            sup.replace_with(f"[{compact}]")
        elif compact != _WS.sub("", sup.get_text()):
            sup.string = text
    for sec in root.find_all("sec"):
        depth = len(sec.find_parents(["sec", "section"]))
        title = sec.find("title", recursive=False)
        if title is not None:
            title.name = f"h{min(6, depth + 2)}"
        sec.name = "section"
    for title in root.find_all("title"):  # 其余的小标题（文本框、附录等）
        title.name = "h4"
    for lst in root.find_all("list"):
        lst.name = "ol" if (lst.get("list-type") or "") in ("order", "number", "ordered") else "ul"
        for label in lst.find_all("label"):
            label.decompose()
    for deflist in root.find_all("def-list"):
        deflist.name = "ul"
        for item in deflist.find_all("def-item"):
            term, definition = _text(item.find("term")), _text(item.find("def"))
            item.clear()
            item.name = "li"
            strong = soup.new_tag("strong")
            strong.string = term
            item.append(strong)
            item.append(f"：{definition}")
    for link in root.find_all(["ext-link", "uri"]):
        href = link.get("xlink:href") or link.get("href") or (link.get_text().strip() if link.name == "uri" else "")
        link.attrs = {}
        if isinstance(href, str) and href.startswith(("http://", "https://")):
            link.name = "a"
            link["href"] = href
        else:
            link.unwrap()
    for name, target in _RENAME.items():
        for node in root.find_all(name):
            node.name = target


def _reference(ref: Tag) -> str:
    cite = ref.find(["mixed-citation", "element-citation", "citation", "nlm-citation"])
    if cite is None:
        return _text(ref)
    if cite.name == "mixed-citation":
        for pub_id in cite.find_all("pub-id"):
            value = pub_id.get_text().strip()
            if value and cite.get_text().count(value) > 1:
                pub_id.decompose()
        return _text(cite)
    # element-citation 没有标点，只有分好的字段：自己拼成一行
    names = []
    for person in cite.find_all("name"):
        names.append(" ".join(part for part in (_text(person.find("surname")), _text(person.find("given-names"))) if part))
    if cite.find("collab") is not None:
        names.append(_text(cite.find("collab")))
    if cite.find("etal") is not None:
        names.append("et al.")
    pages = "–".join(part for part in (_text(cite.find("fpage")), _text(cite.find("lpage"))) if part)
    volume = _text(cite.find("volume")) + (f"({_text(cite.find('issue'))})" if cite.find("issue") is not None else "")
    doi = cite.find("pub-id", attrs={"pub-id-type": "doi"})
    pieces = [
        ", ".join(names),
        _text(cite.find("article-title")) or _text(cite.find("chapter-title")),
        _text(cite.find("source")),
        _text(cite.find("year")),
        ":".join(part for part in (volume, pages) if part),
        f"https://doi.org/{_text(doi)}" if doi is not None else "",
    ]
    line = ". ".join(piece.rstrip(".") for piece in pieces if piece)
    return line or _text(cite)


def _drop_empty_headings(markdown: str) -> str:
    """去掉后面没有内容的标题（它的图片、补充材料、参考文献表已被移走）。"""
    lines = markdown.split("\n")
    while True:
        keep = [True] * len(lines)
        for index, line in enumerate(lines):
            match = re.match(r"(#{1,6})\s", line)
            if not match:
                continue
            following = next((other for other in lines[index + 1 :] if other.strip()), None)
            after = re.match(r"(#{1,6})\s", following) if following is not None else None
            if following is None or (after and len(after.group(1)) <= len(match.group(1))):
                keep[index] = False
        if all(keep):
            return "\n".join(lines)
        lines = [line for line, wanted in zip(lines, keep, strict=True) if wanted]


def jats_to_markdown(xml: str, *, max_references: int = 400) -> str:
    """返回正文（各章节）+ 致谢 + 参考文献的 Markdown；不含标题、作者和摘要。解析不出正文时返回空串。"""
    soup = BeautifulSoup(xml, "lxml-xml")
    article = soup.find("article") or soup
    body = article.find("body")
    if not isinstance(body, Tag):
        return ""
    back = article.find("back")
    references: list[str] = []
    extra: list[str] = []
    # 参考文献表通常在 <back> 里，也有文章把它放在正文末尾
    for ref in article.find_all("ref")[:max_references]:
        for label in ref.find_all("label", recursive=False):
            label.decompose()
        line = _reference(ref)
        if line:
            references.append(line)
    for ref_list in article.find_all("ref-list"):
        ref_list.decompose()
    if isinstance(back, Tag):
        for section in back.find_all(["ack", "app-group", "notes", "glossary"], recursive=False):
            _to_html(section, soup)
            text = tidy_markdown(_to_markdown(section.decode_contents()))
            if text:
                heading = {"ack": "Acknowledgments", "glossary": "Glossary"}.get(section.name)
                has_heading = text.lstrip().startswith("#")
                extra.append(text if has_heading or not heading else f"## {heading}\n\n{text}")
    _to_html(body, soup)
    parts = [_drop_empty_headings(tidy_markdown(_to_markdown(body.decode_contents())))]
    # 不少文章把图注和表格集中放在文末的 <floats-group> 里，不在正文中
    floats = article.find("floats-group")
    if isinstance(floats, Tag):
        _to_html(floats, soup)
        text = tidy_markdown(_to_markdown(floats.decode_contents()))
        if text:
            parts.append(f"## Figures and Tables\n\n{text}")
    parts.extend(_drop_empty_headings(part) for part in extra)
    if references:
        parts.append("## References\n\n" + "\n".join(f"{index}. {line}" for index, line in enumerate(references, 1)))
    return tidy_markdown("\n\n".join(part for part in parts if part))
