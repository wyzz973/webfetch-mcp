import asyncio

import pytest

from webfetch_mcp import detect
from webfetch_mcp.http_fetch import Fetched
from webfetch_mcp.netguard import BlockedAddressError, check_url
from webfetch_mcp.pipeline import sniff_kind


def _fetched(body: bytes, content_type: str = "", url: str = "https://a.com/x") -> Fetched:
    headers = {"content-type": content_type} if content_type else {}
    return Fetched(requested_url=url, final_url=url, status=200, headers=headers, body=body)


def test_sniff_by_content_type():
    assert sniff_kind(_fetched(b"<html></html>", "text/html; charset=utf-8")) == "html"
    assert sniff_kind(_fetched(b"# hi", "text/markdown")) == "markdown"
    assert sniff_kind(_fetched(b"{}", "application/json")) == "json"
    assert sniff_kind(_fetched(b"{}", "application/vnd.api+json")) == "json"
    assert sniff_kind(_fetched(b"a,b", "text/csv")) == "text"
    assert sniff_kind(_fetched(b"\x00\x01", "application/zip")) == "binary"


def test_sniff_by_magic_bytes_when_type_is_missing_or_wrong():
    assert sniff_kind(_fetched(b"%PDF-1.7 ...", "application/octet-stream")) == "pdf"
    assert sniff_kind(_fetched(b"\x89PNG\r\n\x1a\n....", "")) == "image"
    assert sniff_kind(_fetched(b"<!DOCTYPE html><html>", "text/plain")) == "html"
    assert sniff_kind(_fetched(b"# title\n\ntext", "", "https://a.com/readme.md")) == "markdown"
    assert sniff_kind(_fetched(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>", "image/svg+xml")) == "text"


def test_blocked_reason_needs_thin_content():
    # 正文很长时，文中出现"验证码"不算被拦截
    assert detect.blocked_reason(200, {}, "这篇文章讨论验证码 captcha 的原理", 5000) is None
    assert detect.blocked_reason(200, {}, "<title>Just a moment...</title>", 20) is not None
    assert detect.blocked_reason(403, {}, "", 0) == "HTTP 403"
    assert detect.blocked_reason(200, {"cf-mitigated": "challenge"}, "", 9999) is not None
    assert detect.blocked_reason(200, {}, "普通的短页面", 50) is None


def test_is_thin():
    assert detect.is_thin(0, 900, True)  # 只有脚本的空壳
    assert not detect.is_thin(150, 600, False)  # 本来就很短的静态页
    assert detect.is_thin(500, 100_000, True)  # 页面很大却只提取出一点
    assert not detect.is_thin(5000, 100_000, True)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://localhost:8000/",
        "http://10.0.0.5/",
        "http://192.168.1.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.100.100.200/latest/meta-data/",
        "http://[::1]/",
        "http://service.internal/",
    ],
)
def test_private_addresses_are_rejected(url):
    with pytest.raises(BlockedAddressError):
        asyncio.run(check_url(url, allow_private=False))


def test_private_addresses_allowed_when_enabled():
    asyncio.run(check_url("http://127.0.0.1/", allow_private=True))


def test_public_literal_ip_is_allowed():
    asyncio.run(check_url("http://93.184.215.14/", allow_private=False))


def test_script_check_responses_count_as_blocked():
    assert detect.blocked_reason(202, {}, "", 0) is not None
    assert detect.blocked_reason(200, {"x-amzn-waf-action": "challenge"}, "", 5000) is not None
    assert detect.blocked_reason(200, {}, "正在确认你是不是机器人！Anubis", 300) is not None
    assert detect.blocked_reason(202, {}, "", 5000) is None  # 202 但内容完整，不算


def test_unrendered_template_is_thin():
    row = "| {{ll.time}} | ({{ll.h_rank}}){{ll.home}} | {{ll.score}} | {{ll.away}}({{ll.a_rank}}) |\n"
    page = "{{match}}\n\n- {{el.match_status}}\n\n| 比赛时间 | 主队 | 比分 | 客队 |\n| --- | --- | --- | --- |\n" + row * 6
    assert detect.is_thin(2000, 5000, True, page)


def test_link_heavy():
    nav = "\n".join(f"- [栏目{i}的名字比较长一些](https://a.com/{i})" for i in range(60))
    article = "这是一段很长的正文。" * 80 + "[一个链接](https://a.com)"
    assert detect.link_heavy(nav)
    assert not detect.link_heavy(article)


def test_soft_not_found():
    assert detect.soft_not_found("# 404 Not Found\n\n我们无法找到您要找的内容。", 60)
    assert detect.soft_not_found("# 抱歉，页面不存在", 20)
    assert not detect.soft_not_found("# 如何排查 404 Not Found\n\n" + "正文" * 2000, 4000)


def test_template_syntax_inside_long_document_is_not_a_template_page():
    doc = "这是一篇讲 Helm 模板的长文。" * 400 + "例如 {{ .Values.name }}、{{ .Release.Name }} 和 {{ include 'x' . }}。"
    assert not detect.unrendered_template(doc)
    assert not detect.is_thin(6000, 50_000, True, doc)
    assert detect.unrendered_template("{{match}} - {{el.status}} - {{el}} {{ll.time}}")


def test_empty_200_response_is_not_a_success():
    from webfetch_mcp.config import Settings
    from webfetch_mcp.pipeline import Pipeline, _wants_browser

    pipeline = Pipeline(Settings(browser="off", store=False, adapters=False))
    fetched = Fetched(requested_url="https://e.cn/item/1", final_url="https://e.cn/item/1", status=200, headers={"content-type": "text/plain"}, body=b"  ")

    async def scenario():
        document = await pipeline._to_document(fetched, None, "main")
        await pipeline.aclose()
        return document

    document = asyncio.run(scenario())
    assert (document.state, document.reason) == ("thin", "响应内容为空")
    assert _wants_browser(document)  # 值得用浏览器再试一次
