"""HTTP 抓取：内容协商、代理、重试、体积保护、编码识别。"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field

import httpx
from charset_normalizer import from_bytes

from .config import Settings
from .netguard import BlockedAddressError, check_url

# 优先要 Markdown：不少文档站（Cloudflare、Mintlify、OpenAI 文档等）会直接返回原文，省掉正文提取
ACCEPT_MARKDOWN = "text/markdown, text/html;q=0.9, application/xhtml+xml;q=0.9, application/pdf;q=0.8, */*;q=0.5"
ACCEPT_HTML = "text/html, application/xhtml+xml;q=0.9, application/xml;q=0.8, */*;q=0.5"

_RETRY_STATUS = {502, 504}


class FetchError(Exception):
    """抓取失败（网络、协议、地址不合法等）。"""

    def __init__(self, message: str, *, kind: str = "network") -> None:
        super().__init__(message)
        self.kind = kind


@dataclass
class Fetched:
    requested_url: str
    final_url: str
    status: int
    headers: dict[str, str]
    body: bytes
    via: str = "http"  # http | browser
    truncated: bool = False
    elapsed_ms: int = 0
    http_version: str = ""
    notes: list[str] = field(default_factory=list)
    # 仅浏览器渲染时有值
    rendered_text: str | None = None
    title: str | None = None

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "")

    @property
    def mime(self) -> str:
        return self.content_type.split(";")[0].strip().lower()

    @property
    def header_charset(self) -> str | None:
        match = re.search(r"charset\s*=\s*[\"']?([\w.:-]+)", self.content_type, re.I)
        return match.group(1) if match else None


_META_CHARSET = re.compile(rb"<meta[^>]+charset\s*=\s*[\"']?\s*([\w-]+)", re.I)
_XML_DECL = re.compile(rb"^\s*<\?xml[^>]+encoding\s*=\s*[\"']([\w-]+)", re.I)
_CHARSET_ALIASES = {
    "gb2312": "gb18030",
    "gbk": "gb18030",
    "x-gbk": "gb18030",
    "gb_2312-80": "gb18030",
    "utf8": "utf-8",
    "iso-8859-1": "cp1252",
    "latin1": "cp1252",
    "big5": "big5hkscs",
}


def decode_text(body: bytes, header_charset: str | None = None, *, truncated: bool = False) -> tuple[str, str]:
    """把响应体解码为文本，返回 (文本, 实际使用的编码)。

    顺序：BOM → 严格 UTF-8 → 响应头声明 → 页面内 meta 声明 → 统计猜测。
    先试 UTF-8 是因为它能自我校验：很多服务器的响应头写着 ISO-8859-1，页面实际是 UTF-8。
    """
    if body.startswith(b"\xef\xbb\xbf"):
        return body[3:].decode("utf-8", "replace"), "utf-8"
    if body[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return body.decode("utf-16", "replace"), "utf-16"
    try:
        return body.decode("utf-8"), "utf-8"
    except UnicodeDecodeError as exc:
        if truncated and exc.start >= len(body) - 4:
            return body.decode("utf-8", "ignore"), "utf-8"

    declared: list[str] = []
    if header_charset:
        declared.append(header_charset)
    head = body[:4096]
    match = _META_CHARSET.search(head) or _XML_DECL.search(head)
    if match:
        declared.append(match.group(1).decode("ascii", "ignore"))
    declared = [_CHARSET_ALIASES.get(name.lower(), name.lower()) for name in declared]
    for name in declared:
        if name in ("utf-8", "ascii", "us-ascii"):
            continue
        try:
            return body.decode(name), name
        except (UnicodeDecodeError, LookupError):
            continue
    for name in declared:
        if name in ("utf-8", "ascii", "us-ascii"):
            continue
        try:
            return body.decode(name, "replace"), name
        except LookupError:
            continue
    best = from_bytes(body[:200_000]).best()
    encoding = best.encoding if best else "utf-8"
    try:
        return body.decode(encoding, "replace"), encoding
    except LookupError:
        return body.decode("utf-8", "replace"), "utf-8"


def _is_cert_error(exc: BaseException) -> bool:
    seen = 0
    cur: BaseException | None = exc
    while cur is not None and seen < 6:
        if "CERTIFICATE_VERIFY_FAILED" in str(cur) or type(cur).__name__ == "SSLCertVerificationError":
            return True
        cur = cur.__cause__ or cur.__context__
        seen += 1
    return False


def _describe(exc: BaseException) -> str:
    name = type(exc).__name__
    text = str(exc).strip()
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, httpx.TimeoutException)):
        return f"请求超时（{name}）"
    if isinstance(exc, httpx.TooManyRedirects):
        return "重定向次数过多"
    if isinstance(exc, httpx.ConnectError):
        return f"连接失败：{text or name}"
    return f"{name}：{text}" if text else name


class HttpFetcher:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._clients: dict[tuple[bool, bool], httpx.AsyncClient] = {}

    def _client(self, *, http2: bool, verify: bool) -> httpx.AsyncClient:
        key = (http2, verify)
        client = self._clients.get(key)
        if client is None:
            client = httpx.AsyncClient(
                http2=http2,
                verify=verify,
                follow_redirects=True,
                max_redirects=10,
                proxy=self.settings.proxy,
                trust_env=True,
                timeout=httpx.Timeout(connect=10.0, read=20.0, write=10.0, pool=10.0),
                limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
                event_hooks={"request": [self._guard]},
                headers={
                    "User-Agent": self.settings.user_agent,
                    "Accept-Language": self.settings.accept_language,
                },
            )
            self._clients[key] = client
        return client

    async def _guard(self, request: httpx.Request) -> None:
        # 每一跳（含重定向）都会经过这里
        await check_url(str(request.url), allow_private=self.settings.allow_private)

    async def aclose(self) -> None:
        clients, self._clients = list(self._clients.values()), {}
        for client in clients:
            await client.aclose()

    async def fetch(self, url: str, *, accept: str = ACCEPT_MARKDOWN, headers: dict[str, str] | None = None) -> Fetched:
        started = time.monotonic()
        deadline = started + self.settings.http_timeout  # 所有重试加起来的总时限
        notes: list[str] = []
        http2, verify = True, True
        last_exc: BaseException | None = None
        attempts = max(1, self.settings.retries + 1)
        attempt = 0
        while attempt < attempts:
            attempt += 1
            remaining = deadline - time.monotonic()
            if remaining < 1.0:
                break
            try:
                async with asyncio.timeout(remaining):
                    fetched = await self._once(url, accept, headers, http2=http2, verify=verify)
                if fetched.status in _RETRY_STATUS and attempt < attempts:
                    await asyncio.sleep(0.4 * attempt)
                    continue
                fetched.elapsed_ms = int((time.monotonic() - started) * 1000)
                fetched.notes[:0] = notes
                return fetched
            except BlockedAddressError:
                raise
            except (httpx.InvalidURL, httpx.UnsupportedProtocol) as exc:
                raise FetchError(f"URL 不合法：{exc}", kind="bad_url") from exc
            except httpx.TooManyRedirects as exc:
                raise FetchError(_describe(exc), kind="redirect") from exc
            except (httpx.RemoteProtocolError, httpx.LocalProtocolError) as exc:
                last_exc = exc
                if http2:
                    http2 = False
                    notes.append("HTTP/2 协议错误，已降级到 HTTP/1.1")
            except (TimeoutError, httpx.TimeoutException) as exc:
                last_exc = exc
                if time.monotonic() - started > 12.0:
                    break  # 已经等了很久的超时不值得再重试
            except (httpx.HTTPError, OSError) as exc:
                last_exc = exc
                if verify and _is_cert_error(exc):
                    verify = False
                    notes.append("站点证书校验失败，已忽略证书错误后重试")
                    attempt -= 1  # 证书问题不占用重试次数
            if attempt < attempts:
                await asyncio.sleep(0.4 * attempt)
        if last_exc is None:
            raise FetchError("请求超时", kind="timeout")
        kind = "timeout" if isinstance(last_exc, (TimeoutError, httpx.TimeoutException)) else "network"
        raise FetchError(_describe(last_exc), kind=kind) from last_exc

    async def _once(self, url: str, accept: str, headers: dict[str, str] | None, *, http2: bool, verify: bool) -> Fetched:
        client = self._client(http2=http2, verify=verify)
        request_headers = {"Accept": accept, **(headers or {})}
        limit = self.settings.max_bytes
        async with client.stream("GET", url, headers=request_headers) as response:
            chunks: list[bytes] = []
            size = 0
            truncated = False
            async for chunk in response.aiter_bytes():
                if size + len(chunk) > limit:
                    chunks.append(chunk[: limit - size])
                    truncated = True
                    break
                chunks.append(chunk)
                size += len(chunk)
            return Fetched(
                requested_url=url,
                final_url=str(response.url),
                status=response.status_code,
                headers={k.lower(): v for k, v in response.headers.items()},
                body=b"".join(chunks),
                truncated=truncated,
                http_version=response.http_version,
            )
