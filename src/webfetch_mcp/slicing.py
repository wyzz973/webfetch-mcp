"""分页、目录与页内搜索。

所有 offset 都是"转换后的完整 Markdown"里的字符下标；同一 URL 的文档在缓存期内不变，
所以翻页和搜索给出的 offset 可以直接互相使用。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_CJK = re.compile(r"[⺀-鿿가-힯豈-﫿＀-￯]")
_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_FENCE = re.compile(r"^\s{0,3}(```|~~~)")


def estimate_tokens(text: str) -> int:
    """粗略估算 token 数：中日韩文字按每字 1 个，其余按每 3.3 个字符 1 个。"""
    if not text:
        return 0
    cjk = len(_CJK.findall(text))
    return int(cjk + (len(text) - cjk) / 3.3) + 1


def _lines(text: str):
    """逐行产出 (起始下标, 行内容含换行, 是否位于代码块内)。围栏行自身算在代码块内。"""
    pos = 0
    in_code = False
    for line in text.splitlines(keepends=True):
        is_fence = bool(_FENCE.match(line))
        if is_fence:
            yield pos, line, True
            in_code = not in_code
        else:
            yield pos, line, in_code
        pos += len(line)


@dataclass
class Slice:
    text: str
    start: int
    end: int
    total: int
    tokens: int

    @property
    def truncated(self) -> bool:
        return self.end < self.total


def paginate(text: str, offset: int, max_tokens: int) -> Slice:
    """从 offset 起取不超过 max_tokens 的一段，尽量在段落边界收尾，不把代码块拦腰截断。"""
    total = len(text)
    offset = max(0, min(offset, total))
    max_tokens = max(200, max_tokens)
    rest = text[offset:]
    # 起点落在一个超长代码块中间时，后面遇到的第一个围栏是结束围栏
    opens_inside = offset > 0 and len(re.findall(r"^\s{0,3}(?:```|~~~)", text[:offset], re.M)) % 2 == 1
    if estimate_tokens(rest) <= max_tokens:
        body = rest
        end = total
    else:
        used = 0.0
        cut = 0  # 相对 rest 的截断位置
        last_blank = 0  # 最近一个空行之后的位置
        fence_start: int | None = None
        in_code = opens_inside
        for pos, line, _ in _lines(rest):
            cost = estimate_tokens(line)
            if used + cost > max_tokens:
                if pos == 0:
                    # 单行就超预算（如压缩成一行的 JSON）：按字符硬切
                    lo, hi = 1, len(line)
                    while lo < hi:
                        mid = (lo + hi + 1) // 2
                        if estimate_tokens(line[:mid]) <= max_tokens:
                            lo = mid
                        else:
                            hi = mid - 1
                    cut = lo
                else:
                    cut = pos
                break
            used += cost
            if _FENCE.match(line):
                in_code = not in_code
                fence_start = pos if in_code else None
            elif not in_code and not line.strip():
                last_blank = pos + len(line)
            cut = pos + len(line)
        if in_code and fence_start is not None and fence_start > 0.6 * cut:
            cut = fence_start  # 代码块刚开始就要截断，不如整块留给下一页
        elif not in_code and last_blank > 0.75 * cut:
            cut = last_blank
        body = rest[:cut]
        end = offset + cut

    # 起点或终点落在代码块中间时补上围栏，保证这一段单独看也是合法的 Markdown
    shown = body
    if opens_inside:
        shown = "```\n" + shown
    if len(re.findall(r"^\s{0,3}(?:```|~~~)", shown, re.M)) % 2 == 1:
        shown = shown.rstrip("\n") + "\n```\n"
    return Slice(text=shown.strip("\n"), start=offset, end=end, total=total, tokens=estimate_tokens(shown))


def outline(text: str, *, start: int = 0, max_items: int = 30) -> list[tuple[int, int, str]]:
    """返回 start 之后的标题列表 [(offset, 级别, 标题)]；标题太多时先收窄级别再均匀抽样。"""
    items: list[tuple[int, int, str]] = []
    for pos, line, in_code in _lines(text):
        if in_code or pos < start:
            continue
        match = _HEADING.match(line.rstrip("\n"))
        if match:
            items.append((pos, len(match.group(1)), match.group(2).strip()))
    for level in (3, 2, 1):
        if len(items) <= max_items:
            break
        narrowed = [item for item in items if item[1] <= level]
        if narrowed:
            items = narrowed
    if len(items) > max_items:
        step = len(items) / max_items
        items = [items[int(i * step)] for i in range(max_items)]
    return items


def heading_offset(text: str, anchor: str) -> int | None:
    """在 Markdown 里按锚点名找标题（GitHub 风格的 slug 或原文），找不到返回 None。"""
    wanted = _slug(anchor)
    if not wanted:
        return None
    for pos, line, in_code in _lines(text):
        if in_code:
            continue
        match = _HEADING.match(line.rstrip("\n"))
        if match and _slug(match.group(2)) == wanted:
            return pos
    return None


def _slug(value: str) -> str:
    value = re.sub(r"[`*_\[\]()]", "", value.strip().lower())
    value = re.sub(r"[^\w⺀-鿿-]+", "-", value)
    return value.strip("-")


# --------------------------------------------------------------------------- 页内搜索


@dataclass
class _Block:
    start: int
    text: str
    path: tuple[str, ...]
    is_heading: bool


def _blocks(text: str) -> list[_Block]:
    """把文档切成块：每个标题、每个代码块、每个以空行分隔的段落各为一块。"""
    blocks: list[_Block] = []
    stack: list[tuple[int, str]] = []  # 当前所处的标题层级
    cur: list[str] = []
    cur_start = 0
    cur_kind = ""  # "" | "para" | "code"

    def flush() -> None:
        nonlocal cur, cur_kind
        if cur:
            content = "".join(cur).rstrip("\n")
            if content.strip():
                blocks.append(_Block(cur_start, content, tuple(t for _, t in stack), False))
        cur = []
        cur_kind = ""

    for pos, line, in_code in _lines(text):
        if in_code:
            if cur_kind != "code":
                flush()
                cur_start, cur_kind = pos, "code"
            cur.append(line)
            if _FENCE.match(line) and len(cur) > 1:  # 结束围栏
                flush()
            continue
        if cur_kind == "code":
            flush()
        if not line.strip():
            flush()
            continue
        heading = _HEADING.match(line.rstrip("\n"))
        if heading:
            flush()
            level = len(heading.group(1))
            while stack and stack[-1][0] >= level:
                stack.pop()
            blocks.append(_Block(pos, line.rstrip("\n"), tuple(t for _, t in stack), True))
            stack.append((level, heading.group(2).strip()))
            continue
        if cur_kind != "para":
            cur_start, cur_kind = pos, "para"
        cur.append(line)
    flush()
    return blocks


def _terms(query: str) -> tuple[list[str], list[str]]:
    words = [w.lower() for w in query.split() if w]
    fuzzy: list[str] = []
    for word in words:
        if _CJK.search(word) and len(word) > 2:
            fuzzy.extend(word[i : i + 2] for i in range(len(word) - 1))
        else:
            fuzzy.append(word)
    return words, list(dict.fromkeys(fuzzy))


def _excerpt(block: _Block, needles: list[str], pattern: re.Pattern[str] | None, limit: int = 1600) -> str:
    """块太大时只保留命中行附近的内容。"""
    if len(block.text) <= limit:
        return block.text
    lines = block.text.split("\n")
    keep: set[int] = set()
    for index, line in enumerate(lines):
        lowered = line.lower()
        hit = bool(pattern.search(line)) if pattern else any(n in lowered for n in needles)
        if hit:
            keep.update(range(max(0, index - 4), min(len(lines), index + 5)))
    if not keep:
        return block.text[:limit] + "\n…（本段过长，已截断）"
    out: list[str] = []
    previous = -1
    for index in sorted(keep):
        if previous >= 0 and index != previous + 1:
            out.append("…")
        out.append(lines[index])
        previous = index
    result = "\n".join(out)
    if block.text.lstrip().startswith(("```", "~~~")):
        if not result.lstrip().startswith(("```", "~~~")):
            result = "```\n" + result
        if len(re.findall(r"^\s{0,3}(?:```|~~~)", result, re.M)) % 2 == 1:
            result += "\n```"
    return result[: limit * 2]


@dataclass
class SearchResult:
    text: str
    total_hits: int
    shown_hits: int


def search(text: str, query: str, max_tokens: int, *, context: int = 1) -> SearchResult:
    """在文档里找与 query 相关的段落，按原文顺序返回，并带上所属标题路径和 offset。

    匹配由严到宽：整句命中 → 所有词都出现 → 部分词出现（中文长词按二字切分做模糊匹配）。
    query 写成 /正则/ 时按正则匹配。
    """
    query = query.strip()
    blocks = _blocks(text)
    pattern: re.Pattern[str] | None = None
    needles: list[str] = []
    hits: list[int] = []

    if len(query) > 2 and query.startswith("/") and query.endswith("/"):
        try:
            pattern = re.compile(query[1:-1], re.I)
        except re.error:
            pattern = None
    if pattern is not None:
        hits = [i for i, b in enumerate(blocks) if pattern.search(b.text)]
    else:
        phrase = query.lower()
        words, fuzzy = _terms(query)
        lowered = [b.text.lower() for b in blocks]
        hits = [i for i, t in enumerate(lowered) if phrase in t]
        needles = [phrase]
        if not hits and len(words) > 1:
            hits = [i for i, t in enumerate(lowered) if all(w in t for w in words)]
            needles = words
        if not hits and fuzzy:
            scored = []
            for i, t in enumerate(lowered):
                matched = sum(1 for term in fuzzy if term in t)
                if matched and matched >= 0.5 * len(fuzzy):
                    scored.append((matched, i))
            scored.sort(key=lambda item: (-item[0], item[1]))
            hits = sorted(i for _, i in scored[:12])
            needles = fuzzy

    if not hits:
        return SearchResult(text="", total_hits=0, shown_hits=0)

    # 把命中块连同上下文合并成若干连续区间
    ranges: list[list[int]] = []
    for i in hits:
        after = context + 1 if blocks[i].is_heading else context
        lo, hi = max(0, i - context), min(len(blocks) - 1, i + after)
        if ranges and lo <= ranges[-1][1] + 1:
            ranges[-1][1] = max(ranges[-1][1], hi)
        else:
            ranges.append([lo, hi])

    parts: list[str] = []
    used = 0
    shown = 0
    hit_set = set(hits)
    for number, (lo, hi) in enumerate(ranges, 1):
        first = blocks[lo]
        anchor = next((blocks[i] for i in range(lo, hi + 1) if i in hit_set), first)
        path = " > ".join(anchor.path) if anchor.path else "（文档开头）"
        chunk_lines = [f"--- [{number}] offset={first.start} · {path} ---"]
        for i in range(lo, hi + 1):
            chunk_lines.append(_excerpt(blocks[i], needles, pattern) if i in hit_set else blocks[i].text[:800])
        chunk = "\n\n".join(chunk_lines)
        cost = estimate_tokens(chunk)
        if parts and used + cost > max_tokens:
            break
        parts.append(chunk)
        used += cost
        shown += sum(1 for i in range(lo, hi + 1) if i in hit_set)
    return SearchResult(text="\n\n".join(parts), total_hits=len(hits), shown_hits=shown)
