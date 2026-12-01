"""抓取编排：站点官方接口 → HTTP → 类型分流 → 提取 → 判定 → 浏览器兜底 → 论文开放版本 → 本地存档 → 缓存。"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from . import detect, extract, office, slicing
from .adapters import Adapters
from .browser import BrowserPool, BrowserUnavailable
from .cache import Inflight, TTLCache
from .config import Settings
from .document import Document, describe_failure
from .http_fetch import ACCEPT_HTML, ACCEPT_MARKDOWN, Fetched, FetchError, HttpFetcher, decode_text
from .netguard import BlockedAddressError
from .store import PageStore

log = logging.getLogger("webfetch.pipeline")

_WS = re.compile(r"\s+")


__all__ = ["Document", "Pipeline", "normalize_url", "rewrite_url", "sniff_kind"]

# --------------------------------------------------------------------------- URL 处理

# 别人会话里的会话号、过期的人机验证令牌：被搜索引擎连同地址一起收录了，带着它们请求只会更糟
_SESSION_IN_PATH = re.compile(r";jsessionid=[^/?#;]*", re.I)
_STALE_QUERY_KEYS = ("__cf_chl_tk", "__cf_chl_f_tk", "__cf_chl_rt_tk", "__cf_chl_captcha_tk__", "__cf_chl_jschl_tk__")


def normalize_url(raw: str) -> tuple[str, str, str | None]:
    """返回 (用于 HTTP 请求的地址, 用于浏览器导航的地址, 页内锚点)。"""
    url = raw.strip().strip("<>\"'")
    if url.startswith("//"):
        url = "https:" + url
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url):
        url = "https://" + url
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise FetchError(f"URL 不合法：{exc}", kind="bad_url") from exc
    if parts.scheme.lower() not in ("http", "https"):
        raise FetchError(f"只支持 http/https 地址，收到的是 {parts.scheme}://", kind="bad_url")
    if not parts.hostname:
        raise FetchError("URL 缺少主机名", kind="bad_url")
    # 搜索接口会在地址末尾追加分块编号（#1、#separator#2），先去掉
    fragment = re.sub(r"(?:#\d+)+$", "", parts.fragment)
    if fragment.isdigit():
        fragment = ""
    path = _SESSION_IN_PATH.sub("", parts.path) or "/"
    query = parts.query
    if "__cf_chl_" in query:
        query = urlencode([(key, value) for key, value in parse_qsl(query, keep_blank_values=True) if key not in _STALE_QUERY_KEYS])
    base = urlunsplit((parts.scheme.lower(), parts.netloc, path, query, ""))
    if fragment.startswith(("/", "!/")):
        # 前端路由（#/docs/intro）：对浏览器而言是地址的一部分
        return base, f"{base}#{fragment}", None
    anchor = unquote(fragment) if fragment and not fragment.startswith(":~:") else None
    return base, base, anchor


_GH_BLOB = re.compile(r"^https?://github\.com/([^/]+)/([^/]+)/blob/(.+)$", re.I)
_GH_COMMIT = re.compile(r"^https?://github\.com/([^/]+)/([^/]+)/commit/([0-9a-f]{7,40})/?$", re.I)


def rewrite_url(url: str) -> tuple[str, str] | None:
    """对少数站点改用更适合读取的等价地址，返回 (新地址, 说明)。"""
    bare = url.split("?", 1)[0]
    match = _GH_BLOB.match(bare)
    if match:
        owner, repo, rest = match.groups()
        return f"https://raw.githubusercontent.com/{owner}/{repo}/{rest}", "GitHub 文件页：已直接读取原始文件"
    if _GH_COMMIT.match(bare):
        return bare.rstrip("/") + ".patch", "GitHub 提交页：已直接读取 patch 文本"
    return None


# --------------------------------------------------------------------------- 类型判断

_TEXT_MIMES = {
    "application/xml", "application/javascript", "application/x-javascript", "application/ecmascript",
    "application/rss+xml", "application/atom+xml", "application/x-yaml", "application/yaml", "application/toml",
    "application/x-sh", "application/x-ndjson", "application/sql", "application/x-httpd-php", "application/csv",
    "application/x-tex", "application/x-latex", "application/x-ipynb+json",
}  # fmt: skip
_GENERIC_MIMES = {"", "application/octet-stream", "binary/octet-stream", "application/force-download", "application/x-download", "application/download"}
_MARKDOWN_EXT = (".md", ".markdown", ".mdx", ".mdown")
_IMAGE_MAGIC = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF87a", "image/gif"), (b"GIF89a", "image/gif"))
_HTML_HEAD = re.compile(rb"^\s*(?:<!doctype\s+html|<html[\s>]|<head[\s>]|<body[\s>])|<html[\s>]", re.I)


def _looks_textual(sample: bytes) -> bool:
    if not sample:
        return True
    if b"\x00" in sample:
        return False
    control = sum(1 for byte in sample if byte < 9 or 13 < byte < 32)
    return control < 0.02 * len(sample)


def sniff_kind(fetched: Fetched) -> str:
    mime = fetched.mime
    body = fetched.body
    head = body[:2048]
    path = urlsplit(fetched.final_url).path.lower()
    if body[:5] == b"%PDF-" or mime == "application/pdf":
        return "pdf"
    if office.sniff(body, mime, path):
        return "office"
    stripped = head.lstrip()
    is_svg = mime == "image/svg+xml" or stripped.startswith(b"<svg") or (stripped.startswith(b"<?xml") and b"<svg" in head)
    if is_svg:
        return "text"
    if mime.startswith("image/"):
        return "image"
    for magic, _ in _IMAGE_MAGIC:
        if body.startswith(magic):
            return "image"
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return "image"
    if mime in ("text/html", "application/xhtml+xml"):
        return "html"
    if mime in ("text/markdown", "text/x-markdown"):
        return "markdown"
    if mime in ("application/json", "application/ld+json", "text/json") or mime.endswith("+json"):
        return "json"
    if mime.startswith("text/") or mime in _TEXT_MIMES or mime.endswith("+xml"):
        if mime == "text/plain" and _HTML_HEAD.search(head):
            return "html"
        return "markdown" if path.endswith(_MARKDOWN_EXT) else "text"
    if mime in _GENERIC_MIMES:
        if _HTML_HEAD.search(head):
            return "html"
        if _looks_textual(body[:4096]):
            if path.endswith(_MARKDOWN_EXT):
                return "markdown"
            return "json" if stripped[:1] in (b"{", b"[") else "text"
    return "binary"


# --------------------------------------------------------------------------- 编排


class Pipeline:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.http = HttpFetcher(settings)
        self.browser = BrowserPool(settings)
        self._docs: TTLCache[Document] = TTLCache(settings.cache_max_items, settings.cache_ttl)
        self._raw: TTLCache[Fetched] = TTLCache(64, settings.cache_ttl)
        self._inflight: Inflight[Document] = Inflight()
        # 浏览器渲染也被拦下的站点，短时间内不再重复尝试（每次都要白等十几秒）
        self._browser_refused: TTLCache[str] = TTLCache(2048, 600.0)
        self.adapters = Adapters(settings, self.http, self._live_page)
        self.store: PageStore | None = None
        if settings.store:
            self.store = PageStore(settings.data_dir / "pages.sqlite3", max_age_days=settings.store_days, max_mb=settings.store_max_mb)

    async def aclose(self) -> None:
        await self.http.aclose()
        await self.browser.aclose()
        if self.store is not None:
            self.store.close()

    async def get(self, raw_url: str, *, mode: str = "main", render: str = "auto", fresh: bool = False) -> Document:
        """抓取并转换一个地址。任何失败都体现在返回文档的 state 上，不抛异常（URL 本身不合法除外）。"""
        url, nav_url, anchor = normalize_url(raw_url)
        key = f"{mode}|{render}|{nav_url}|{anchor or ''}"
        if not fresh:
            cached = self._docs.get(key)
            if cached is not None:
                return cached
        document = await self._inflight.run(key, lambda: self._build(url, nav_url, anchor, mode, render, fresh))
        # 失败的结果只短暂缓存，避免对同一个坏地址反复重试，也不耽误之后恢复；
        # 旧副本和只有一部分的内容缓存几分钟，够翻页用，之后会再试一次实时抓取
        if document.complete:
            ttl = self.settings.cache_ttl
        elif document.state == "ok":
            ttl = min(300.0, self.settings.cache_ttl)
        else:
            ttl = min(60.0, self.settings.cache_ttl)
        if document.image is None:  # 图片体积大且重新获取很便宜，不占缓存
            self._docs.set(key, document, ttl)
        return document

    async def _build(self, url: str, nav_url: str, anchor: str | None, mode: str, render: str, fresh: bool) -> Document:
        started = time.monotonic()
        document = await self._build_inner(url, nav_url, anchor, mode, render, fresh)
        document.requested_url = nav_url
        document.mode = mode
        document.elapsed_ms = int((time.monotonic() - started) * 1000)
        document.fetched_at = time.time()
        return document

    async def _build_inner(self, url: str, nav_url: str, anchor: str | None, mode: str, render: str, fresh: bool) -> Document:
        use_adapters = self.adapters.enabled and mode != "raw"
        document: Document | None = None
        if use_adapters and render != "always":
            document = await self.adapters.first(url, mode=mode, render=render)
        if document is None:
            document = await self._live(url, nav_url, anchor, mode, render, fresh)
            if use_adapters and document.state in ("blocked", "thin", "error", "http_error") and document.reason not in ("address", "bad_url"):
                alternative = await self.adapters.fallback(url, document, mode=mode, render=render)
                if alternative is not None:
                    document = alternative
        if self.store is None or mode == "raw":
            return document
        key = f"{mode}|{nav_url}|{anchor or ''}"
        if document.complete:
            await asyncio.to_thread(self.store.put, key, document)
            return document
        if document.state == "unsupported" or document.reason in ("address", "bad_url"):
            return document
        saved = await asyncio.to_thread(self.store.get, key)
        if saved is None:
            return document
        saved.stale_at = saved.fetched_at
        saved.stale_reason = describe_failure(document) if document.state != "ok" else "这次只拿到了题录和摘要"
        return saved

    async def _live_page(self, url: str, mode: str, render: str) -> Document:
        """供站点适配去读另一个地址（如论文的开放获取版本）：只走实时抓取，不再套适配和存档。"""
        target, nav_url, _ = normalize_url(url)
        return await self._live(target, nav_url, None, mode, render, False)

    async def _live(self, url: str, nav_url: str, anchor: str | None, mode: str, render: str, fresh: bool) -> Document:
        """实时抓取：HTTP 直连，必要时浏览器渲染。"""
        host = urlsplit(url).hostname or ""
        http_doc: Document | None = None
        if render != "always":
            http_doc = await self._via_http(url, anchor, mode, fresh)
            if render == "never" or not _wants_browser(http_doc):
                return http_doc
            if not self.browser.enabled:
                http_doc.notes.append("浏览器渲染已关闭，无法进一步尝试")
                return http_doc
            refused = None if fresh else self._browser_refused.get(host)
            if refused:
                http_doc.notes.append(f"该站点几分钟前用浏览器渲染也被拦截（{refused}），本次没有重复尝试")
                return http_doc
        try:
            browser_doc = await self._via_browser(nav_url, anchor, mode, fresh)
        except BlockedAddressError as exc:
            return http_doc or _error_document(nav_url, str(exc), reason="address")
        except (BrowserUnavailable, FetchError) as exc:
            if http_doc is None:
                return _error_document(nav_url, f"浏览器渲染失败：{exc}")
            http_doc.notes.append(f"已尝试浏览器渲染但未成功：{exc}")
            return http_doc
        except Exception as exc:  # noqa: BLE001 —— 浏览器侧的意外错误不应让整个请求失败
            log.exception("浏览器渲染异常：%s", nav_url)
            if http_doc is None:
                return _error_document(nav_url, f"浏览器渲染异常：{type(exc).__name__}")
            http_doc.notes.append(f"已尝试浏览器渲染但出现异常：{type(exc).__name__}")
            return http_doc
        if browser_doc.state == "blocked":
            self._browser_refused.set(host, browser_doc.reason or "被拦截")
        if http_doc is None:
            return browser_doc
        if _prefer_browser(http_doc, browser_doc):
            why = http_doc.reason or {"thin": "内容过少", "error": "请求失败"}.get(http_doc.state, http_doc.state)
            browser_doc.notes.insert(0, f"HTTP 直连结果不可用（{why}），已改用浏览器渲染")
            chosen = browser_doc
        else:
            http_doc.notes.append("已尝试浏览器渲染，没有得到更完整的内容")
            chosen = http_doc
        if _genuinely_short(http_doc, browser_doc, chosen):
            # 两条路径拿到的内容差不多：页面本身就这么短，不是没加载出来
            chosen.state, chosen.reason = "ok", ""
        return chosen

    # ------------------------------------------------------------------ 两条抓取路径

    async def _fetch_http(self, url: str, accept: str, fresh: bool) -> Fetched:
        key = f"http|{accept}|{url}"
        if not fresh:
            cached = self._raw.get(key)
            if cached is not None:
                return cached
        fetched = await self.http.fetch(url, accept=accept)
        if len(fetched.body) <= 2 * 1024 * 1024:  # 原始响应只缓存小的，控制内存占用
            self._raw.set(key, fetched)
        return fetched

    async def _via_http(self, url: str, anchor: str | None, mode: str, fresh: bool) -> Document:
        accept = ACCEPT_MARKDOWN if mode == "main" else ACCEPT_HTML
        notes: list[str] = []
        fetched: Fetched | None = None
        rule = rewrite_url(url) if mode != "raw" else None
        if rule:
            try:
                candidate = await self._fetch_http(rule[0], accept, fresh)
                if candidate.status < 400:
                    fetched = candidate
                    notes.append(rule[1])
            except (FetchError, BlockedAddressError):
                fetched = None
        if fetched is None:
            try:
                fetched = await self._fetch_http(url, accept, fresh)
            except BlockedAddressError as exc:
                return _error_document(url, str(exc), reason="address")
            except FetchError as exc:
                return _error_document(url, f"HTTP 请求失败：{exc}", reason=exc.kind)
        document = await self._to_document(fetched, anchor, mode)
        document.notes[:0] = notes
        return document

    async def _via_browser(self, nav_url: str, anchor: str | None, mode: str, fresh: bool) -> Document:
        key = f"browser|{nav_url}"
        fetched = None if fresh else self._raw.get(key)
        if fetched is None:
            fetched = await self.browser.fetch(nav_url)
            if len(fetched.body) <= 2 * 1024 * 1024:
                self._raw.set(key, fetched)
        return await self._to_document(fetched, anchor, mode, force_html=True)

    # ------------------------------------------------------------------ 响应 → 文档

    async def _to_document(self, fetched: Fetched, anchor: str | None, mode: str, *, force_html: bool = False) -> Document:
        kind = "html" if force_html else sniff_kind(fetched)
        document = Document(
            requested_url=fetched.requested_url,
            final_url=fetched.final_url,
            status=fetched.status,
            via=fetched.via,
            kind=kind,
            state="ok",
            content_type=fetched.content_type,
            size=len(fetched.body),
            notes=list(fetched.notes),
        )
        if fetched.truncated:
            document.notes.append(f"响应体超过 {self.settings.max_bytes // (1024 * 1024)} MB 上限，只读取了开头部分")

        extracted: extract.Extracted
        raw_sample = ""
        raw_len = len(fetched.body)
        has_script = False
        if mode == "raw":
            document.kind = "raw"
            if kind in ("image", "binary", "pdf", "office"):
                extracted = extract.Extracted(markdown="", extractor="raw", notes=[f"二进制内容（{fetched.mime or '未知类型'}，{raw_len:,} 字节），raw 模式无法以文本返回"])
            else:
                text, _ = decode_text(fetched.body, fetched.header_charset, truncated=fetched.truncated)
                extracted = extract.Extracted(markdown=text, extractor="raw", text_len=len(_WS.sub("", text)))
        elif kind == "html":
            html, _ = decode_text(fetched.body, fetched.header_charset, truncated=fetched.truncated)
            raw_len = len(html)
            lowered_head = html[:60_000].lower()
            has_script = "<script" in lowered_head
            raw_sample = f"{fetched.title or ''}\n{fetched.rendered_text[:5000]}" if fetched.rendered_text is not None else html[:60_000]
            extracted = await asyncio.to_thread(extract.extract_html, html, fetched.final_url, mode=mode, anchor=anchor)
            rendered = (fetched.rendered_text or "").strip()
            if rendered and extracted.text_len < 0.3 * len(_WS.sub("", rendered)) and len(rendered) > 500:
                # DOM 转换结果远少于浏览器实际显示的文字（如内容在 shadow DOM 里），退回可见文本
                extracted = extract.Extracted(
                    markdown=rendered, title=extracted.title or fetched.title, extractor="visible-text",
                    text_len=len(_WS.sub("", rendered)), meta=extracted.meta,
                )  # fmt: skip
            if not extracted.title and fetched.title:
                extracted.title = fetched.title
        elif kind in ("markdown", "text", "json"):
            text, _ = decode_text(fetched.body, fetched.header_charset, truncated=fetched.truncated)
            if kind == "markdown":
                extracted = extract.extract_markdown(text)
                if anchor:
                    extracted.anchor_offset = slicing.heading_offset(extracted.markdown, anchor)
            elif kind == "json":
                extracted = extract.extract_json(text)
            else:
                extracted = extract.extract_text(text)
        elif kind == "pdf":
            try:
                extracted = await asyncio.to_thread(extract.extract_pdf, fetched.body)
            except Exception as exc:  # noqa: BLE001 —— 损坏的 PDF 可能抛出各种解析异常
                extracted = extract.Extracted(markdown="", extractor="pdf", notes=[f"PDF 解析失败：{type(exc).__name__}"])
        elif kind == "office":
            fmt = office.sniff(fetched.body, fetched.mime, urlsplit(fetched.final_url).path) or ""
            extracted = await asyncio.to_thread(office.extract_office, fetched.body, fmt)
        elif kind == "image":
            extracted = await asyncio.to_thread(extract.extract_image, fetched.body, fetched.mime)
        else:
            extracted = extract.Extracted(
                markdown="", extractor="binary",
                notes=[f"二进制内容（{fetched.mime or '未知类型'}，{raw_len:,} 字节），无法转换为文本"],
            )  # fmt: skip

        document.markdown = extracted.markdown
        document.title = extracted.title
        document.extractor = extracted.extractor
        document.text_len = extracted.text_len
        document.meta = extracted.meta
        document.image = extracted.image
        document.anchor_offset = extracted.anchor_offset
        document.notes.extend(extracted.notes)

        # 判定状态
        if fetched.status in (404, 410):
            document.state, document.reason = "not_found", f"HTTP {fetched.status}"
        elif kind == "html" and mode != "raw":
            reason = detect.blocked_reason(fetched.status, fetched.headers, raw_sample, extracted.text_len)
            thin = detect.is_thin(extracted.text_len, raw_len, has_script, extracted.markdown)
            if thin and fetched.via == "browser" and extracted.text_len >= 300 and not detect.unrendered_template(extracted.markdown):
                # 浏览器已经把脚本跑完了，拿到几百字就是这个页面的真实内容，不再因为"短"而存疑
                thin = False
            if reason:
                document.state, document.reason = "blocked", reason
            elif detect.soft_not_found(extracted.markdown, extracted.text_len):
                document.state, document.reason = "not_found", "页面内容提示不存在"
            elif fetched.status >= 500:
                document.state, document.reason = "http_error", f"HTTP {fetched.status}"
            elif thin:
                document.state, document.reason = "thin", "内容过少"
            elif extracted.extractor == "full-auto" and has_script and fetched.via == "http" and detect.link_heavy(extracted.markdown):
                document.state, document.reason = "thin", "没有识别出正文，页面以链接为主"
            elif fetched.status >= 400:
                document.state, document.reason = "http_error", f"HTTP {fetched.status}"
        elif kind in ("markdown", "text", "json") and mode != "raw" and fetched.status < 400 and not extracted.markdown.strip():
            # 有些站点对非浏览器请求回一个空的 200
            document.state, document.reason = "thin", "响应内容为空"
        elif kind == "binary" and mode != "raw":
            document.state, document.reason = "unsupported", f"不支持的文件类型 {fetched.mime or '未知'}"
        elif kind == "pdf" and mode != "raw" and not extracted.markdown:
            document.state, document.reason = "unsupported", "PDF 里没有可提取的文字"
        elif kind == "office" and mode != "raw" and not extracted.markdown:
            document.state, document.reason = "unsupported", "文档里没有可提取的文字"
        elif fetched.status in detect.CHALLENGE_STATUS:
            document.state, document.reason = "blocked", f"HTTP {fetched.status}"
        elif fetched.status >= 400:
            document.state, document.reason = "http_error", f"HTTP {fetched.status}"
        return document


def _wants_browser(document: Document) -> bool:
    if document.reason == "address" or document.reason == "bad_url":
        return False
    if document.state == "error":
        return True  # 连接层面的失败有时只针对非浏览器客户端，值得用浏览器再试一次
    if document.state == "thin" and document.text_len == 0:
        return True  # 什么都没给：可能只是不理会非浏览器请求
    return document.kind == "html" and document.state in ("blocked", "thin")


def _prefer_browser(http_doc: Document, browser_doc: Document) -> bool:
    if browser_doc.state == "ok" and http_doc.state != "ok":
        return True
    if http_doc.state == "ok" and browser_doc.state != "ok":
        return False
    if http_doc.state == "error":
        return True
    return browser_doc.text_len > 1.2 * http_doc.text_len


def _genuinely_short(http_doc: Document, browser_doc: Document, chosen: Document) -> bool:
    if chosen.state != "thin" or "blocked" in (http_doc.state, browser_doc.state):
        return False
    if chosen.text_len < 300 or detect.login_hint(chosen.markdown) or detect.unrendered_template(chosen.markdown):
        return False
    low, high = sorted((http_doc.text_len, browser_doc.text_len))
    return low > 0 and high <= 1.3 * low


def _error_document(url: str, message: str, *, reason: str = "") -> Document:
    return Document(requested_url=url, final_url=url, state="error", reason=reason, notes=[message])
