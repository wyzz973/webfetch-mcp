"""浏览器渲染：用真实的 Chromium 加载页面，处理必须执行脚本才有内容的站点。

浏览器按需启动、空闲一段时间后自动关闭。这里不做任何指纹伪装，也不处理验证码：
页面自带的脚本检查由浏览器照常执行，过不去的就如实报告为被拦截。
"""

from __future__ import annotations

import asyncio
import logging
import time
from urllib.parse import urlsplit

from . import detect
from .config import Settings
from .http_fetch import Fetched, FetchError
from .netguard import BlockedAddressError, check_url

log = logging.getLogger("webfetch.browser")

_BLOCKED_RESOURCES = {"image", "media", "font"}
_PROBE_JS = "() => [document.title || '', document.body ? document.body.innerText.slice(0, 800) : '', document.body ? document.body.innerText.length : 0]"


class BrowserUnavailable(Exception):
    """浏览器渲染不可用（未安装、启动失败或已关闭）。"""


def _launch_failure(exc: Exception) -> str:
    """把浏览器启动失败的原因说成人话。最常见的两种：浏览器没下载、系统缺运行库。"""
    text = str(exc).strip()
    if "missing dependencies" in text or "error while loading shared libraries" in text:
        return "系统缺少运行浏览器需要的库（Debian/Ubuntu 上用 root 运行 ./install.sh 会自动装齐）"
    if "Executable doesn't exist" in text or "is not found at" in text or "not installed" in text:
        return "这个浏览器还没有安装"
    return (text.splitlines()[0] if text else type(exc).__name__)[:120]


class BrowserPool:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = asyncio.Lock()
        self._slots = asyncio.Semaphore(max(1, settings.browser_concurrency))
        self._playwright = None
        self._browser = None
        self._context = None
        self._active = 0
        self._served = 0
        self._last_used = 0.0
        self._reaper: asyncio.Task[None] | None = None
        self._failure: tuple[float, str] | None = None
        self.channel_in_use: str | None = None

    @property
    def enabled(self) -> bool:
        return self.settings.browser.lower() != "off"

    # ------------------------------------------------------------------ 生命周期

    async def _ensure(self) -> None:
        async with self._lock:
            if self._browser is not None and self._browser.is_connected():
                if self._served >= 300 and self._active == 0:
                    await self._new_context()  # 定期换上下文，释放积累的内存和 cookie
                return
            if self._failure and time.monotonic() - self._failure[0] < 300:
                raise BrowserUnavailable(self._failure[1])
            try:
                from playwright.async_api import async_playwright
            except ImportError as exc:
                self._failure = (time.monotonic(), "未安装 playwright，浏览器渲染不可用")
                raise BrowserUnavailable(self._failure[1]) from exc

            try:
                self._playwright = await async_playwright().start()
            except Exception as exc:  # noqa: BLE001 —— 驱动程序起不来时抛的是笼统的 Exception
                first_line = (str(exc).strip().splitlines() or [type(exc).__name__])[0][:120]
                message = (
                    f"Playwright 的驱动程序无法启动（{first_line}）。常见原因是系统缺少 libatomic 这个库："
                    "Debian/Ubuntu 上执行 apt install libatomic1，CentOS/RHEL 上执行 yum install libatomic；"
                    "或者用 root 在项目目录重新运行 ./install.sh"
                )
                self._playwright = None
                self._failure = (time.monotonic(), message)
                raise BrowserUnavailable(message) from exc
            configured = self.settings.browser_channel
            channels: list[str | None] = [configured] if configured else ["chromium", "chrome", "msedge", None]
            errors: list[str] = []
            for channel in channels:
                options: dict = {"headless": True, "args": ["--disable-dev-shm-usage", "--no-first-run"]}
                if channel:
                    options["channel"] = channel
                proxy = self._proxy_options()
                if proxy:
                    options["proxy"] = proxy
                try:
                    self._browser = await self._playwright.chromium.launch(**options)
                    self.channel_in_use = channel or "headless-shell"
                    break
                except Exception as exc:  # noqa: BLE001 —— 逐个通道尝试，失败原因汇总后一起报告
                    errors.append(f"{channel or '默认'}: {_launch_failure(exc)}")
            if self._browser is None:
                await self._playwright.stop()
                self._playwright = None
                message = "无法启动浏览器（" + "；".join(errors) + "）。修复办法：在项目目录运行 ./install.sh"
                self._failure = (time.monotonic(), message)
                raise BrowserUnavailable(message)
            self._failure = None
            await self._new_context()
            log.info("浏览器已启动，通道：%s", self.channel_in_use)
            if self._reaper is None or self._reaper.done():
                self._reaper = asyncio.create_task(self._reap())

    async def probe(self) -> str:
        """启动一次浏览器确认它可用，返回实际使用的通道；不可用时抛 BrowserUnavailable。"""
        if not self.enabled:
            raise BrowserUnavailable("已通过 WEBFETCH_BROWSER=off 关闭")
        await self._ensure()
        return self.channel_in_use or ""

    def _proxy_options(self) -> dict | None:
        raw = self.settings.outbound_proxy
        if not raw:
            return None
        parts = urlsplit(raw)
        if not parts.hostname:
            return None
        server = f"{parts.scheme or 'http'}://{parts.hostname}" + (f":{parts.port}" if parts.port else "")
        options: dict = {"server": server}
        if parts.username:
            options["username"] = parts.username
            options["password"] = parts.password or ""
        if self.settings.no_proxy:
            options["bypass"] = self.settings.no_proxy
        return options

    async def _new_context(self) -> None:
        if self._context is not None:
            try:
                await self._context.close()
            except Exception:  # noqa: BLE001
                pass
        locale = self.settings.accept_language.split(",")[0].split(";")[0].strip() or "zh-CN"
        self._context = await self._browser.new_context(
            locale=locale,
            viewport={"width": 1280, "height": 900},
            ignore_https_errors=True,
        )
        self._served = 0

    async def _reap(self) -> None:
        while True:
            await asyncio.sleep(30)
            async with self._lock:
                if self._browser is None:
                    return
                idle = time.monotonic() - self._last_used
                if self._active == 0 and idle > self.settings.browser_idle_seconds:
                    await self._shutdown()
                    log.info("浏览器空闲 %.0f 秒，已关闭", idle)
                    return

    async def _shutdown(self) -> None:
        for closer in (self._context, self._browser):
            if closer is not None:
                try:
                    await closer.close()
                except Exception:  # noqa: BLE001
                    pass
        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception:  # noqa: BLE001
                pass
        self._context = self._browser = self._playwright = None

    async def aclose(self) -> None:
        if self._reaper is not None:
            self._reaper.cancel()
        async with self._lock:
            await self._shutdown()

    # ------------------------------------------------------------------ 抓取

    async def fetch(self, url: str) -> Fetched:
        if not self.enabled:
            raise BrowserUnavailable("浏览器渲染已关闭（WEBFETCH_BROWSER=off）")
        await check_url(url, allow_private=self.settings.allow_private)
        async with self._slots:
            await self._ensure()
            self._active += 1
            started = time.monotonic()
            page = await self._context.new_page()
            try:
                return await asyncio.wait_for(self._render(page, url, started), timeout=self.settings.browser_timeout + 25)
            except asyncio.TimeoutError as exc:
                raise FetchError("浏览器渲染超时", kind="timeout") from exc
            finally:
                self._active -= 1
                self._served += 1
                self._last_used = time.monotonic()
                try:
                    await page.close()
                except Exception:  # noqa: BLE001
                    pass

    async def _route(self, route) -> None:
        request = route.request
        try:
            if request.resource_type in _BLOCKED_RESOURCES:
                await route.abort()
                return
            if not self.settings.allow_private:
                try:
                    await check_url(request.url, allow_private=False)
                except BlockedAddressError:
                    await route.abort("blockedbyclient")
                    return
            await route.continue_()
        except Exception:  # noqa: BLE001 —— 页面关闭后仍可能有在途请求
            pass

    async def _render(self, page, url: str, started: float) -> Fetched:
        from playwright.async_api import Error as PlaywrightError
        from playwright.async_api import TimeoutError as PlaywrightTimeout

        notes: list[str] = []
        navigation: dict = {"status": 0, "headers": {}}

        def on_response(response) -> None:
            try:
                if response.request.is_navigation_request() and response.frame == page.main_frame:
                    navigation["status"] = response.status
                    navigation["headers"] = dict(response.headers)
            except Exception:  # noqa: BLE001
                pass

        page.on("response", on_response)
        await page.route("**/*", self._route)
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=int(self.settings.browser_timeout * 1000))
        except PlaywrightTimeout:
            notes.append("页面加载超时，返回的是已加载出来的部分")
        except PlaywrightError as exc:
            first_line = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
            raise FetchError(f"浏览器导航失败：{first_line[:200]}", kind="browser") from exc

        await self._settle(page)
        try:
            # 滚到底触发懒加载
            await page.evaluate("() => window.scrollTo(0, document.documentElement.scrollHeight)")
            await page.wait_for_timeout(350)
        except PlaywrightError:
            pass
        try:
            html = await page.content()
            title, _, _ = await page.evaluate(_PROBE_JS)
            text = await page.evaluate("() => document.body ? document.body.innerText : ''")
        except PlaywrightError as exc:
            raise FetchError(f"读取渲染结果失败：{str(exc).splitlines()[0][:200]}", kind="browser") from exc

        headers = {k.lower(): v for k, v in navigation["headers"].items()}
        headers["content-type"] = "text/html; charset=utf-8"
        return Fetched(
            requested_url=url,
            final_url=page.url,
            status=navigation["status"],
            headers=headers,
            body=html.encode("utf-8", "replace"),
            via="browser",
            elapsed_ms=int((time.monotonic() - started) * 1000),
            notes=notes,
            rendered_text=text,
            title=title,
        )

    async def _settle(self, page) -> None:
        """等页面内容稳定下来。

        很多站点先返回一个壳，再由脚本填内容或跳转一次。这里轮询可见文字的长度，连续几次不变
        就认为稳定。如果当前显示的是站点的访问检查页，则多等一会儿——这类检查通常会自动放行。
        """
        from playwright.async_api import Error as PlaywrightError

        try:
            await page.wait_for_load_state("load", timeout=8000)
        except PlaywrightError:
            pass
        try:
            # 正文经常是 load 之后才通过接口取回来的；网络安静下来再看内容，等不到就算了
            await page.wait_for_load_state("networkidle", timeout=4000)
        except PlaywrightError:
            pass
        deadline = time.monotonic() + 6.0
        hard_deadline = time.monotonic() + 8.0  # 访问检查页最多等这么久；评测里等更久也没有多放行一个
        last = -1
        stable = 0
        while time.monotonic() < hard_deadline:
            try:
                title, sample, size = await page.evaluate(_PROBE_JS)
            except PlaywrightError:  # 正在跳转
                title, sample, size = "", "", -1
            if size >= 0 and size == last:
                stable += 1
            else:
                stable = 0
            last = size
            checking = size < 1500 and detect.has_challenge_markers(f"{title}\n{sample}")
            if not checking:
                if stable >= 2 and size > 200:
                    return
                if stable >= 5 or time.monotonic() > deadline:
                    return
            await page.wait_for_timeout(400)
