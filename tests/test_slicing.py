from webfetch_mcp import slicing

DOC = """# 标题

第一段，介绍背景。

## 安装

先执行下面的命令：

```bash
# 这一行是注释不是标题
pip install webfetch-mcp
```

## 配置

配置项写在环境变量里，例如 WEBFETCH_PORT。

### 代理

出站代理通过 WEBFETCH_PROXY 设置。
"""


def test_estimate_tokens_counts_cjk_heavier_than_latin():
    assert slicing.estimate_tokens("中文中文中文中文中文") > slicing.estimate_tokens("abcdefghij")


def test_paginate_returns_everything_when_within_budget():
    piece = slicing.paginate(DOC, 0, 10_000)
    assert not piece.truncated
    assert piece.end == len(DOC)


def test_paginate_pages_cover_whole_document_without_gaps():
    offset, seen = 0, []
    for _ in range(200):
        piece = slicing.paginate(DOC, offset, 200)
        seen.append((piece.start, piece.end))
        assert piece.end > piece.start
        if not piece.truncated:
            break
        offset = piece.end
    assert seen[0][0] == 0 and seen[-1][1] == len(DOC)
    assert all(a[1] == b[0] for a, b in zip(seen, seen[1:], strict=False))


def test_paginate_keeps_code_fences_balanced():
    long_code = "```python\n" + "\n".join(f"x{i} = {i}" for i in range(400)) + "\n```\n"
    doc = "# t\n\n前言。\n\n" + long_code + "\n结尾。\n"
    offset = 0
    for _ in range(100):
        piece = slicing.paginate(doc, offset, 300)
        fences = [line for line in piece.text.splitlines() if line.startswith("```")]
        assert len(fences) % 2 == 0
        if not piece.truncated:
            break
        offset = piece.end


def test_outline_ignores_headings_inside_code():
    titles = [title for _, _, title in slicing.outline(DOC)]
    assert titles == ["标题", "安装", "配置", "代理"]


def test_outline_offsets_point_at_heading_lines():
    for offset, level, title in slicing.outline(DOC):
        assert DOC[offset:].startswith("#" * level + " " + title)


def test_search_phrase_hit_reports_section_path_and_offset():
    result = slicing.search(DOC, "WEBFETCH_PROXY", 2000)
    assert result.total_hits == 1
    assert "标题 > 配置 > 代理" in result.text
    assert "出站代理" in result.text


def test_search_all_terms_and_no_hit():
    assert slicing.search(DOC, "pip 命令", 2000).total_hits >= 1
    assert slicing.search(DOC, "完全不存在的词xyz", 2000).total_hits == 0


def test_search_regex():
    result = slicing.search(DOC, "/WEBFETCH_[A-Z]+/", 2000)
    assert result.total_hits == 2


def test_heading_offset_matches_slug():
    offset = slicing.heading_offset("# A\n\n## Getting Started\n\ntext\n", "getting-started")
    assert offset is not None
    assert "## Getting Started".startswith("##")
    assert "# A\n\n## Getting Started\n\ntext\n"[offset:].startswith("## Getting Started")
