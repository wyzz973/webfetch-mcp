"""公式，以及 LaTeXML 生成的论文页：转 Markdown 之前先把 DOM 整理成转得出来的样子。

MathML 直接转成文字是没法读的：一个公式会输出两遍（一遍是丢了结构的符号，一遍是附带的 TeX 源码），
分式、上下标全都看不出来。这里把每个公式换成它自带的 TeX 源码，行内用 $...$，独占一行的用 $$...$$。

arXiv 的 HTML 全文页（还有 ar5iv）是 LaTeXML 从论文源码转出来的，另有几处要处理：
行间公式排在表格里，脚注内容嵌在标记后面，列表项自带一份编号，页面上的日期可能是转换当天的日期。
"""

from __future__ import annotations

import datetime as dt
import json
import re

from bs4 import BeautifulSoup, NavigableString, Tag

_WS = re.compile(r"\s+")

# --------------------------------------------------------------------------- 公式

_TEX_WRAPPED = re.compile(r"^\{\s*\\displaystyle\b(.*)\}$", re.S)
_TEX_LEADING = re.compile(r"^\\displaystyle\b\s*")
_INNER_DOLLAR = re.compile(r"(?<!\\)\$+")
_PICTURE = re.compile(r"\\pgfpicture\b.*?\\endpgfpicture\b", re.S)
# 公式的外壳：除了 MathML，里面还装着同一个公式的另一份渲染结果（KaTeX 的 HTML、维基百科的图片），要整个换掉
_SHELL = re.compile(r"^(?:katex(?:-display|-mathml)?|mwe-math-\S+|MathJax\S*)$")
_SHELL_BLOCK = re.compile(r"^(?:katex-display|mwe-math-element-block|MathJax_Display)$")


def _wraps_whole(tex: str) -> bool:
    """开头的 { 是不是和结尾的 } 配成一对，即整个式子被一对花括号包着。"""
    depth = 0
    index = 0
    while index < len(tex):
        char = tex[index]
        if char == "\\":
            index += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index == len(tex) - 1
        index += 1
    return False


def tidy_tex(tex: str) -> str:
    """去掉只管排版、与内容无关的外层指令。

    维基百科把每个公式包成 {\\displaystyle ...}，LaTeXML 在多行公式的每一格前面加 \\displaystyle。
    源码里偶尔还夹着切换数学模式用的 $（如 siunitx 的数值转出来是 18.3\\pm$0.1$），而这里本来就要用 $ 包住
    整个公式，夹在中间的会把定界符弄乱，所以换成空格。
    公式里嵌着 TikZ 图形时，源码中对应的是几千字符的底层绘图指令，没有可读性，换成一个占位说明。
    """
    tex = _PICTURE.sub(r"\\text{[picture omitted]}", tex)
    tex = _WS.sub(" ", _INNER_DOLLAR.sub(" ", tex)).strip()
    for _ in range(3):
        wrapped = _TEX_WRAPPED.match(tex)
        if wrapped and _wraps_whole(tex):
            tex = wrapped.group(1).strip()
            continue
        trimmed = _TEX_LEADING.sub("", tex)
        if trimmed == tex:
            break
        tex = trimmed
    # 源码以"\ "（强制空格）结尾时，去掉空白后剩下的反斜杠会把紧跟着的结束定界符 $ 转义掉
    if (len(tex) - len(tex.rstrip("\\"))) % 2:
        tex = tex[:-1].rstrip()
    return tex


def math_tex(math: Tag) -> str:
    """一个 MathML 公式的 TeX 源码。LaTeXML、KaTeX、维基百科生成的公式都带着它；没有则返回空串。"""
    for annotation in math.find_all("annotation"):
        if "tex" in str(annotation.get("encoding") or "").lower():
            tex = tidy_tex(annotation.get_text())
            if tex:
                return tex
    packed = math.get("data-mw")  # 维基百科现在直接输出 MathML，源码放在这个属性的 JSON 里
    if isinstance(packed, str) and "extsrc" in packed:
        try:
            source = json.loads(packed)["body"]["extsrc"]
        except (ValueError, KeyError, TypeError):
            source = None
        if isinstance(source, str) and source.strip():
            return tidy_tex(source)
    alt = math.get("alttext")
    return tidy_tex(alt) if isinstance(alt, str) else ""


def _inside(node: Tag, root: Tag) -> bool:
    return any(parent is root for parent in node.parents)


def normalize_math(root: Tag, soup: BeautifulSoup) -> None:
    """把 root 里的 MathML 公式换成 TeX 源码。没有附带源码的公式保持原样，只去掉其中重复的注解。"""
    for math in list(root.find_all("math")):
        if not _inside(math, root) or math.find_parent("math") is not None:
            continue  # 已经随外壳一起换掉了，或者嵌在另一个公式里
        tex = math_tex(math)
        if not tex:
            for extra in math.find_all(["annotation", "annotation-xml"]):
                extra.decompose()
            continue
        target: Tag = math
        block = str(math.get("display") or "").lower() == "block"
        node = math.parent
        while isinstance(node, Tag) and node is not root:
            classes = node.get("class") or []
            if not any(_SHELL.match(name) for name in classes):
                break
            block = block or any(_SHELL_BLOCK.match(name) for name in classes)
            target, node = node, node.parent
        if math.find_parent(["td", "th"]) is not None:
            # 表格单元格里的竖线会被当成列分隔符，换成等价的写法
            tex = tex.replace("\\|", "\\Vert ").replace("|", "\\vert ")
        if block:
            replacement: Tag | NavigableString = soup.new_tag("p")
            replacement.string = f"$${tex}$$"
        else:
            replacement = NavigableString(f"${tex}$")
        target.replace_with(replacement)


# --------------------------------------------------------------------------- LaTeXML 页面


def _equations(root: Tag, soup: BeautifulSoup) -> None:
    """行间公式：LaTeXML 用表格排版（公式在中间的格子里，编号在最右一格），还原成每行一个 $$...$$，编号写成 \\tag{}。"""
    for table in list(root.select("table.ltx_eqn_table")):
        if not _inside(table, root):
            continue
        block = soup.new_tag("div")
        if table.get("id"):
            block["id"] = table["id"]
        for row in table.find_all("tr"):
            if row.find_parent("table") is not table:
                continue
            line = soup.new_tag("p")
            holder = row.parent if isinstance(row.parent, Tag) and row.parent.name == "tbody" else None
            anchor = row.get("id") or (holder.get("id") if holder is not None else None)
            if anchor:
                line["id"] = anchor
            number = ""
            formulas: list[str] = []
            content: list[Tag] = []
            only_formulas = True
            for cell in row.find_all(["td", "th"], recursive=False):
                if "ltx_eqn_eqno" in (cell.get("class") or []):
                    number = _WS.sub(" ", cell.get_text()).strip()
                    continue
                maths = [math for math in cell.find_all("math") if math.find_parent("math") is None]
                sources = [math_tex(math) for math in maths]
                loose = "".join(str(text) for text in cell.find_all(string=True) if text.find_parent("math") is None)
                if not maths and not loose.strip():
                    continue
                content.append(cell)
                formulas.extend(sources)
                if loose.strip() or not all(sources):
                    only_formulas = False
            if not content:
                continue
            label = number[1:-1].strip() if number.startswith("(") and number.endswith(")") else number
            if only_formulas:
                line.string = "$$" + " ".join(formulas) + (f" \\tag{{{label}}}" if label else "") + "$$"
            else:
                # 公式和文字混排的行（如多行公式中间插的一句话）：原样留成一段，其中的公式之后按行内公式处理
                for cell in content:
                    for math in cell.find_all("math"):
                        math["display"] = "inline"
                    for child in list(cell.contents):
                        line.append(child)
                    line.append(" ")
                if number:
                    line.append(number)
            block.append(line)
        if block.contents:
            table.replace_with(block)
        else:
            table.decompose()


def _blank(node: object) -> bool:
    """空白文字或换行标签。"""
    if isinstance(node, Tag):
        return node.name == "br"
    return not str(node).strip()


def _notes(root: Tag, soup: BeautifulSoup) -> None:
    """脚注：内容嵌在标记后面的隐藏元素里，直接转会成"^1^^1^1脚注文字"连在正文里。改成"^1^ (footnote: 脚注文字)"。"""
    for note in reversed(root.select(".ltx_note")):  # 倒序：先处理嵌在别的脚注里的
        if not _inside(note, root):
            continue
        marks = note.find_all("sup", class_="ltx_note_mark")
        mark = _WS.sub("", marks[0].get_text()) if marks else ""
        roles = [name.removeprefix("ltx_role_") for name in note.get("class") or [] if name.startswith("ltx_role_")]
        role = roles[0] if roles else "footnote"
        replacement = soup.new_tag("span")
        if mark:
            sup = soup.new_tag("sup")
            sup.string = mark
            replacement.append(sup)
        content = note.find(class_="ltx_note_content")
        if isinstance(content, Tag):
            for extra in content.find_all(["sup", "span"], recursive=False):
                if {"ltx_note_mark", "ltx_tag_note", "ltx_note_type"} & set(extra.get("class") or []):
                    extra.decompose()
            children = list(content.contents)
            while children and _blank(children[0]):
                children.pop(0)
            while children and _blank(children[-1]):
                children.pop()
            if children and role != "footnotemark":  # footnotemark 只是指向别处那条脚注的记号
                # 源码里脚注文字的前后带着换行和缩进，不去掉的话括号里会平白多出空行
                if isinstance(children[0], NavigableString):
                    children[0] = NavigableString(str(children[0]).lstrip())
                if isinstance(children[-1], NavigableString):
                    children[-1] = NavigableString(str(children[-1]).rstrip())
                replacement.append(f" ({role}: ")
                for child in children:
                    replacement.append(child)
                replacement.append(")")
        note.replace_with(replacement)


_BULLETS = frozenset("•·∙◦○▪‣–—-*")


def _items(root: Tag) -> None:
    """列表项开头自带一份编号或圆点，而转成 Markdown 时列表本身还会再生成一份：两份一样的去掉一份。"""
    for tag in list(root.select("li > .ltx_tag_item")):
        item = tag.parent
        holder = item.parent if isinstance(item, Tag) else None
        if not isinstance(item, Tag) or not isinstance(holder, Tag):
            continue
        label = _WS.sub("", tag.get_text())
        if holder.name == "ul" and (not label or label in _BULLETS):
            tag.decompose()
        elif holder.name == "ol":
            start = str(holder.get("start") or "1")
            position = (int(start) if start.isdigit() else 1) + len(item.find_previous_siblings("li"))
            number = re.fullmatch(r"\(?(\d+)[.)]?", label)
            if number and int(number.group(1)) == position:
                tag.decompose()


def _listings(root: Tag) -> None:
    """算法和代码清单：每一行是一个块，行号和内容之间在源码里隔着换行，转出来行号会单独占一行。把一行之内的换行并成空格。"""
    for line in root.select(".ltx_listingline"):
        for text in line.find_all(string=True):
            if "\n" in text and text.find_parent("math") is None:
                text.replace_with(NavigableString(_WS.sub(" ", str(text))))


_MONTHS = {name: number for number, name in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_DATE_ISO = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_DATE_MONTH_FIRST = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b")
_DATE_DAY_FIRST = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})\b")


def loose_date(text: str) -> dt.date | None:
    """从一小段文字里认出一个写到"日"的日期（2025-05-06、May 6, 2025、6 May 2025）；认不出返回 None。"""
    found: list[tuple[int, int, int]] = []
    match = _DATE_ISO.search(text)
    if match:
        found.append((int(match.group(1)), int(match.group(2)), int(match.group(3))))
    match = _DATE_MONTH_FIRST.search(text)
    if match and match.group(1)[:3].lower() in _MONTHS:
        found.append((int(match.group(3)), _MONTHS[match.group(1)[:3].lower()], int(match.group(2))))
    match = _DATE_DAY_FIRST.search(text)
    if match and match.group(2)[:3].lower() in _MONTHS:
        found.append((int(match.group(3)), _MONTHS[match.group(2)[:3].lower()], int(match.group(1))))
    for year, month, day in found:
        try:
            return dt.date(year, month, day)
        except ValueError:
            continue
    return None


def _dates(root: Tag, soup: BeautifulSoup) -> None:
    """标题下面的日期：源码里写 \\today（或没写日期）时，印出来的是转换页面那天的日期，不是论文的日期。

    arXiv 的页面在角上印有这一版的提交日期。标题下的日期如果比它还晚，就不可能是论文自己的日期，去掉。
    """
    stamp = soup.find(id="watermark-tr")
    submitted = loose_date(stamp.get_text(" ")) if isinstance(stamp, Tag) else None
    if submitted is None:
        return
    for printed in list(root.select(".ltx_dates")):
        date = loose_date(printed.get_text(" "))
        if date is not None and date > submitted + dt.timedelta(days=3):
            printed.decompose()


def normalize_latexml(root: Tag, soup: BeautifulSoup) -> None:
    """整理 LaTeXML 生成的论文页。要在 normalize_math 之前调用（行间公式在这里连同表格一起处理）。"""
    _equations(root, soup)
    _notes(root, soup)
    _items(root)
    _listings(root)
    _dates(root, soup)
