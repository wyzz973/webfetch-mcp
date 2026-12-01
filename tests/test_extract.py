from webfetch_mcp import extract
from webfetch_mcp.http_fetch import decode_text
from webfetch_mcp.pipeline import normalize_url, rewrite_url

ARTICLE = """<html><head><title>示例文章 - 某站</title></head><body>
<nav class="navbar"><a href="/">首页</a><a href="/a">示例文章的导航重复标题文字在这里出现一次</a></nav>
<div id="wrap">
  <div class="intro"><h1>示例文章</h1><p>导语段落：这篇文章讲的是如何把网页正文提取出来并保持结构完整不丢失。</p></div>
  <div class="body">
    <h2 id="install">安装步骤<a class="headerlink" href="#install">¶</a></h2>
    <p>第一步需要先安装依赖，下面的命令会把所需的包全部装好，请耐心等待完成。</p>
    <div class="highlight-python notranslate"><div class="highlight"><pre><span class="k">import</span> os
print(os.getcwd())</pre></div></div>
    <h2 id="usage">使用方法</h2>
    <p>安装完成以后就可以开始使用了，调用入口函数并传入网址即可得到整理好的正文。</p>
    <p>更多细节请参考<a href="/docs/detail">详细文档</a>，里面有每个参数的解释和完整示例代码。</p>
    <table><tr><th>参数</th><th>含义</th></tr><tr><td>url</td><td>要抓取的地址</td></tr></table>
  </div>
  <div class="comments"><p>评论区：写得不错。</p></div>
</div>
<footer>版权所有</footer>
<script>var tracking = "不应该出现在结果里";</script>
</body></html>"""


def test_main_keeps_intro_headings_code_language_and_table():
    result = extract.extract_html(ARTICLE, "https://example.com/post/1")
    md = result.markdown
    assert result.extractor == "container"
    assert "导语段落" in md  # 导语和主体不在同一个父元素里，也不能丢
    assert "## 安装步骤" in md and "¶" not in md
    assert "```python" in md and "print(os.getcwd())" in md
    assert "| 参数 | 含义 |" in md
    assert "[详细文档](https://example.com/docs/detail)" in md
    assert "tracking" not in md and "版权所有" not in md and "评论区" not in md


def test_anchor_offset_points_at_section():
    result = extract.extract_html(ARTICLE, "https://example.com/post/1", anchor="usage")
    assert result.anchor_offset is not None
    assert result.markdown[result.anchor_offset :].startswith("## 使用方法")


def test_full_mode_keeps_navigation():
    result = extract.extract_html(ARTICLE, "https://example.com/post/1", mode="full")
    assert "首页" in result.markdown and "tracking" not in result.markdown


def test_decode_prefers_valid_utf8_over_wrong_header():
    body = "中文内容".encode()
    assert decode_text(body, "iso-8859-1") == ("中文内容", "utf-8")


def test_decode_gbk_from_meta():
    body = b'<html><head><meta charset="gb2312"></head><body>' + "简体中文页面".encode("gbk") + b"</body></html>"
    text, encoding = decode_text(body, None)
    assert "简体中文页面" in text and encoding == "gb18030"


def test_normalize_url_strips_search_chunk_suffix_and_keeps_anchor():
    assert normalize_url("https://a.com/p#1") == ("https://a.com/p", "https://a.com/p", None)
    assert normalize_url("https://a.com/p#separator#1")[2] == "separator"
    assert normalize_url("https://a.com/p?x=1#section-2#3") == ("https://a.com/p?x=1", "https://a.com/p?x=1", "section-2")
    assert normalize_url("a.com/p")[0] == "https://a.com/p"
    base, nav, anchor = normalize_url("https://a.com/#/docs/intro")
    assert (base, nav, anchor) == ("https://a.com/", "https://a.com/#/docs/intro", None)


def test_rewrite_github_blob_to_raw():
    new, _ = rewrite_url("https://github.com/o/r/blob/main/docs/a.md?plain=1")
    assert new == "https://raw.githubusercontent.com/o/r/main/docs/a.md"
    assert rewrite_url("https://github.com/o/r") is None


def test_published_date_only_from_explicit_fields():
    assert extract._published_date('<meta property="article:published_time" content="2026-03-19T07:36:00+08:00">') == "2026-03-19"
    assert extract._published_date('<meta content="2025/11/02 10:00" name="pubdate">') == "2025-11-02"
    assert extract._published_date('{"@type":"Article","datePublished":"2024-07-01T00:00:00Z"}') == "2024-07-01"
    # 版权年份、正文里出现的日期都不能当成发布日期
    assert extract._published_date('<meta name="copyright" content="2019-01-16"><p>成立于 2010年3月14日</p>') is None


def test_long_single_paragraph_article_still_locates_container():
    paragraph = "这是一篇只有一个超长段落的文章，" + "内容一句接一句没有换行，" * 60
    html = f"""<html><head><title>长段落</title></head><body>
    <div class="has-sidebar layout"><div class="sidebar"><a href="/x">别的文章标题一</a><a href="/y">别的文章标题二</a></div>
    <div class="post"><h1>长段落</h1><p>{paragraph}</p></div></div></body></html>"""
    result = extract.extract_html(html, "https://example.com/p")
    assert result.extractor == "container"
    assert "别的文章标题一" not in result.markdown
    assert "内容一句接一句没有换行" in result.markdown
